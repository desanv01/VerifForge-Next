"""Fake-only exact native-authority association checks. No native controller load."""
from dataclasses import replace
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from veriforge.vivado.repair_execution import ControllerInstallation, PrivateFixedBatchAdapter
from test_repair_execution import setup, synthetic_xdc_admission_for_fake_tool_tests


def admission(tmp_path,profile):
    prepared,baseline,hooks=setup(tmp_path)
    prepared=replace(prepared,pins=replace(prepared.pins,profile=profile))
    launcher=tmp_path/'vivado.bat';launcher.write_bytes(b'rem fake inert launcher')
    installation=ControllerInstallation(tmp_path,tmp_path/'installed'/'controller.py',
        launcher=launcher,launcher_sha256=sha256(launcher.read_bytes()).hexdigest())
    adapter=PrivateFixedBatchAdapter(tmp_path,'U6-EXACT-REVIEW',installation=installation)
    control=tmp_path/'.coordination';control.mkdir()
    path=control/'current-state.json'
    reservation={'owner':adapter.owner,'vivado_binding':adapter.reservation_binding(prepared)}
    return prepared,hooks,adapter,path,reservation


def save(path,reservation):
    path.write_text(json.dumps({'control':'RUNNING','resource_reservations':{'engineering_tool':reservation}}))


@pytest.mark.parametrize('profile',('synthesis','routed'))
@pytest.mark.parametrize('field',('missing_binding','owner','profile','baseline_sha256','original_plan_sha256',
    'candidate_plan_sha256','installation_sha256','controller_sha256','recipe_sha256','launcher_sha256','unknown'))
def test_other_reviewed_association_refuses_before_controller_load(tmp_path,monkeypatch,profile,field):
    prepared,hooks,adapter,path,reservation=admission(tmp_path,profile)
    if field=='missing_binding':reservation.pop('vivado_binding')
    elif field=='owner':reservation['owner']='U6-OTHER'
    elif field=='unknown':reservation['vivado_binding']['unreviewed_extra']='ignored?' 
    else:reservation['vivado_binding'][field]='wrong'
    save(path,reservation)
    monkeypatch.setattr(adapter,'_load_controller',lambda job:pytest.fail('mismatched grant reached code load'))
    with pytest.raises(ValueError,match='exact canonical main grant'):
        adapter.execute(prepared,hooks,300)


@pytest.mark.parametrize('profile',('synthesis','routed'))
def test_exact_reviewed_binding_is_polled_for_revocation(tmp_path,monkeypatch,profile):
    prepared,hooks,adapter,path,reservation=admission(tmp_path,profile);save(path,reservation)
    probes=[]
    def fake_attempt(**kwargs):
        probes.append(kwargs['control_probe']())
        reservation['vivado_binding']['candidate_plan_sha256']='f'*64;save(path,reservation)
        probes.append(kwargs['control_probe']())
        # Return infrastructure failure through the fake protocol; no process.
        return {'success':False,'limit_reason':'control_or_reservation_changed','receipt_persisted':False}
    monkeypatch.setattr(adapter,'_load_controller',lambda job:SimpleNamespace(
        ATTEMPT=prepared.directory/'candidate',run_attempt=fake_attempt))
    output=adapter.execute(prepared,hooks,300)
    assert probes==[True,False]
    assert output.infrastructure_error=='native_receipt_unavailable'


def test_missing_launcher_cannot_create_reviewed_binding(tmp_path):
    prepared,hooks,adapter,path,reservation=admission(tmp_path,'synthesis')
    adapter.installation=replace(adapter.installation,launcher=None,launcher_sha256=None)
    with pytest.raises(ValueError,match='host-reviewed launcher'):adapter.reservation_binding(prepared)


@pytest.mark.parametrize('stage', ('before_load', 'poll'))
def test_duplicate_nested_binding_fails_closed(tmp_path, monkeypatch, stage):
    prepared, hooks, adapter, path, reservation = admission(tmp_path, 'synthesis')
    save(path, reservation)
    exact = path.read_text()
    field = '"native_job_id":'
    assert exact.count(field) == 1
    ambiguous = exact.replace(field, field + ' "other-job", ' + field)

    if stage == 'before_load':
        path.write_text(ambiguous)
        monkeypatch.setattr(adapter, '_load_controller',
                            lambda job: pytest.fail('ambiguous grant reached controller load'))
        with pytest.raises(ValueError, match='exact canonical main grant'):
            adapter.execute(prepared, hooks, 300)
        return

    probes = []

    def fake_attempt(*, control_probe, **kwargs):
        probes.append(control_probe())
        path.write_text(ambiguous)
        probes.append(control_probe())
        return {'success': False, 'limit_reason': 'control_or_reservation_changed',
                'receipt_persisted': False}

    monkeypatch.setattr(adapter, '_load_controller', lambda job: SimpleNamespace(
        ATTEMPT=prepared.directory/'candidate', run_attempt=fake_attempt))
    adapter.execute(prepared, hooks, 300)
    assert probes == [True, False]
