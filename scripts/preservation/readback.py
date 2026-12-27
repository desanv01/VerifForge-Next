"""Independent restricted-role SQL checks and release of verified, synthetic members only."""
import io
import json
import zipfile

from .capture import commit, encoded, sha
from .census import require_match as require

# Read native bytes, not row fingerprints from the comparison engine. An inner
# join alone could hide orphans, so the census also pins every relation and key.
QUERY = """
BEGIN READ ONLY;
SET LOCAL ROLE vf_reader;
SELECT json_build_object(
 'sealed', current_user='vf_reader' AND current_setting('transaction_read_only')='on'
   AND NOT EXISTS (SELECT FROM pg_class t JOIN pg_namespace n ON n.oid=t.relnamespace
     WHERE n.nspname='public' AND t.relkind='r' AND
       (has_table_privilege(t.oid,'DELETE,TRUNCATE,TRIGGER,REFERENCES')
        OR has_any_column_privilege(t.oid,'INSERT,UPDATE'))),
 'records', (SELECT json_agg(json_build_array(i.project_id,i.id,v.id,v.ordinal,v.content_hash,
    encode(v.content,'hex'),a.artifact_id,a.identity_key,a.sha256,a.size_bytes,encode(a.data,'hex'),
    l.campaign_id,l.attempt_id,l.experiment_id) ORDER BY v.ordinal,a.artifact_id)
   FROM investigations i JOIN investigation_versions v
     ON i.id=v.investigation_id AND i.project_id=v.project_id
   JOIN investigation_artifacts a ON v.id=a.version_id AND v.revision_id=a.native_revision_id
   JOIN investigation_execution_links l ON v.id=l.version_id AND v.project_id=l.project_id
     AND a.native_attempt_id=l.attempt_id WHERE i.owner='local'));
ROLLBACK;
"""


def independent(sql, files):
    result = json.loads(sql(QUERY))
    require(result["sealed"] is True and len(result["records"]) == 6, "Readback authority")
    seen, ids, versions = {}, set(), {}
    for project, group, version, ordinal, pin, content, name, key, checksum, size, raw, *links in result["records"]:
        require((project,group)==("rehearsal","history")
                and (version,ordinal) in {("parent",1),("child",2)}
                and links == [k+"-"+version for k in ("campaign","attempt","experiment")],
                "Crossed execution link")
        body = bytes.fromhex(content)
        envelope = json.loads(body)
        parent = "" if ordinal == 1 else "parent"
        require(sha(body) == pin and envelope["parent"] == parent
                and envelope["attempt"]==links[1] and envelope["revision"]==version,
                "Envelope differs")
        path = version+"/"+name
        data = bytes.fromhex(raw)
        require(key==sha(encoded([name,version,links[1]])) and versions.get(version,pin)==pin,
                "Wrong identity key or conflicting envelope")
        require(key not in ids and path not in seen and data==files[path] and len(data)==size
                and sha(data)==checksum==envelope["manifest"][name],"Missing or wrong artifact")
        ids.add(key)
        seen[path] = sha(data)
        versions[version] = pin
    require(len(ids)==6 and len(versions)==2 and len(files)==7 and
            seen["parent/stimulus.txt"]==seen["child/stimulus.txt"], "Incomplete associations")
    with zipfile.ZipFile(io.BytesIO(files["exports/replay-export/archive.zip"])) as archive:
        require(sorted(archive.namelist())==["report.json","result.json","stimulus.txt"]
                and all(archive.read(k)==files["child/"+k] for k in archive.namelist()),
                "Archive differs")
    return dict(versions=versions, memberships=seen, distinct_keys=len(ids), sealed=True)


def publish(folder, report, projection, files):
    from . import fixtures
    require(files==fixtures.artifacts() and projection["investigations"]==fixtures.history(),
            "Unexpected published membership")
    folder.mkdir()
    items = []
    def register(name, raw):
        key = sha(name.encode())
        checksum = commit(folder / key, raw)
        items.append(dict(id=key,name=name.replace("/","-"),size=len(raw),sha256=checksum))
        return key

    refs = {name:register(name,raw) for name,raw in sorted(files.items())}
    for item in projection["investigations"]:
        item["artifacts"] = [refs[name] for name in item["artifacts"]]
    raw = encoded(dict(report, members=items, history=projection))
    register("preservation.json",raw)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf,"w") as archive:
        for name, data in {"preservation.json":raw,**files}.items():
            archive.writestr(name,data)
    register("preservation.zip",buf.getvalue())
    return {**projection,"downloads":items}
