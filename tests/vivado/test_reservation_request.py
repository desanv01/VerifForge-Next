"""Offline review-request production path; no grant, controller import or launch."""
from dataclasses import replace
import json

import pytest

from veriforge.vivado.repair_execution import PrivateFixedBatchAdapter, RepairHooks
from veriforge.vivado.investigation import VivadoExecution, investigate_vivado_reports
from test_repair_execution import setup, report_bytes, synthetic_xdc_admission_for_fake_tool_tests
from test_vivado_repair_runtime import runtime_for
from test_launcher_identity import fake_controller


@pytest.fixture
def inert_hooks():
    def unexpected_hook():
        pytest.fail('wrong-job grant reached an execution hook')

    return RepairHooks(
        control_running=unexpected_hook,
        reservation_owned=unexpected_hook,
        cancelled=unexpected_hook,
        available_physical_bytes=unexpected_hook,
        monotonic=unexpected_hook,
    )


def admitted(tmp_path,monkeypatch,missing=0,*,report_only=False):
    prepared,baseline,hooks=setup(tmp_path,missing=missing)
    if report_only:
        baseline=investigate_vivado_reports(
            baseline.project,VivadoExecution('not_run',None,baseline.execution.receipt_sha256),
            report_bytes(missing,wns=-0.1),
        )
    runtime,pins=runtime_for(tmp_path,prepared,hooks)
    controller=fake_controller(tmp_path,monkeypatch)
    runtime.installation=replace(runtime.installation,synthesis_controller=controller)
    runtime.runner=PrivateFixedBatchAdapter(tmp_path,'U6-REVIEW-REQUEST',installation=runtime.installation)
    ticket=runtime.prepare(tmp_path/'source',tmp_path/'proposal',baseline,pins)
    runtime.hooks_factory=lambda job:pytest.fail('offline request reached execution hooks')
    monkeypatch.setattr(runtime.runner,'_load_controller',lambda job:pytest.fail('offline request imported controller'))
    return runtime,ticket,baseline


def test_runtime_produces_exact_review_request_without_issuing_grant(tmp_path,monkeypatch):
    runtime,ticket,baseline=admitted(tmp_path,monkeypatch)
    request=runtime.reservation_request(ticket.job_id,baseline,expected_candidate_plan_sha256=ticket.candidate_plan_sha256)
    assert set(request)=={'owner','vivado_binding'}and request['owner']=='U6-REVIEW-REQUEST'
    assert request['vivado_binding']['candidate_plan_sha256']==ticket.candidate_plan_sha256
    assert request['vivado_binding']['native_job_id']==ticket.job_id
    assert request['vivado_binding']['baseline_sha256']==baseline.investigation_sha256
    assert request['vivado_binding']['installation_sha256']==runtime.installation.identity_sha256
    assert not (tmp_path/'.coordination/current-state.json').exists()
    assert not (runtime.root/ticket.job_id/'operation-claim.json').exists()
    assert str(tmp_path)not in json.dumps(request)


def test_exact_grant_cannot_be_reused_for_second_job_with_same_plans(tmp_path,monkeypatch,inert_hooks):
    runtime,first,baseline=admitted(tmp_path,monkeypatch)
    first_snapshot=runtime._load(first.job_id,baseline,first.candidate_plan_sha256)
    second=runtime.prepare(tmp_path/'source',tmp_path/'proposal',baseline,first_snapshot.pins)
    assert first.job_id != second.job_id
    first_request=runtime.reservation_request(
        first.job_id,baseline,expected_candidate_plan_sha256=first.candidate_plan_sha256)
    second_request=runtime.reservation_request(
        second.job_id,baseline,expected_candidate_plan_sha256=second.candidate_plan_sha256)
    assert second_request == {
        **first_request,
        'vivado_binding': {**first_request['vivado_binding'],'native_job_id':second.job_id},
    }

    control=tmp_path/'.coordination'
    control.mkdir()
    (control/'current-state.json').write_text(json.dumps({
        'control':'RUNNING','resource_reservations':{'engineering_tool':first_request},
    }))
    second_snapshot=runtime._load(second.job_id,baseline,second.candidate_plan_sha256)
    with pytest.raises(ValueError,match='exact canonical main grant'):
        runtime.runner.execute(second_snapshot,inert_hooks,300)


def test_complete_retained_reports_do_not_authorize_reservation(tmp_path,monkeypatch):
    runtime,ticket,baseline=admitted(tmp_path,monkeypatch,report_only=True)
    assert baseline.complete_report_set
    assert not ticket.blockers
    with pytest.raises(ValueError,match='baseline evidence incomplete'):
        runtime.reservation_request(
            ticket.job_id,baseline,expected_candidate_plan_sha256=ticket.candidate_plan_sha256)


def test_read_only_grant_checks_exact_snapshot_and_strict_current_document(tmp_path,monkeypatch):
    runtime,ticket,baseline=admitted(tmp_path,monkeypatch)
    prepared=runtime._load(ticket.job_id,baseline,ticket.candidate_plan_sha256)
    pinned=dict(expected_candidate_plan_sha256=ticket.candidate_plan_sha256)
    request=runtime.reservation_request(ticket.job_id,baseline,**pinned)
    control=tmp_path/'.coordination'
    control.mkdir()
    state=control/'current-state.json'

    def permitted(pins=prepared.pins):
        return runtime.reservation_granted(ticket.job_id,baseline,expected_pins=pins,**pinned)

    assert not permitted()
    raw=json.dumps({'control':'RUNNING','resource_reservations':{'engineering_tool':request}})
    state.write_text(raw)
    assert permitted()
    assert not permitted(replace(prepared.pins,io_requirements_sha256='f'*64))
    state.write_text(raw.replace('"native_job_id":','"native_job_id":"other", "native_job_id":'))
    assert not permitted()
    state.write_text(raw)
    manifest=prepared.directory/'job.json'
    saved_manifest=manifest.read_bytes()
    manifest.write_bytes(saved_manifest.replace(b'"job_id":',b'"job_id":"other", "job_id":'))
    with pytest.raises(ValueError,match='ambiguous prepared job manifest'):
        permitted()
    manifest.write_bytes(saved_manifest)
    (prepared.directory/'execution-started.json').write_bytes(b'uncertain prior effect')
    with pytest.raises(ValueError,match='unclaimed prepared candidate'):
        permitted()
    assert not (prepared.directory/'operation-claim.json').exists()


@pytest.mark.parametrize('change',('missing_io','ticket','controller','launcher','requirements','claim'))
def test_review_request_refuses_missing_or_changed_prerequisite(tmp_path,monkeypatch,change):
    runtime,ticket,baseline=admitted(tmp_path,monkeypatch,missing=12 if change=='missing_io'else 0)
    expected=ticket.candidate_plan_sha256
    if change=='ticket':expected='e'*64
    elif change=='controller':runtime.installation.synthesis_controller.write_bytes(b'changed controller')
    elif change=='launcher':runtime.installation.launcher.write_bytes(b'rem changed launcher')
    elif change=='requirements':runtime.requirements_document.write_bytes(b'changed requirement')
    elif change=='claim':(runtime.root/ticket.job_id/'operation-claim.json').write_bytes(b'uncertain prior operation')
    with pytest.raises(ValueError):
        runtime.reservation_request(ticket.job_id,baseline,expected_candidate_plan_sha256=expected)
