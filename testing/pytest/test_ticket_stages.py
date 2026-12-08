"""
Multi-stage services: a service lists 'stages' in its service.json (e.g. a GPU stage
then a CPU stage). A ticket starts in the first stage; the provider that finishes a
stage sets the status to 'ready', which moves its results to stages/<stage> and puts
the ticket in the next stage, back in the queue. Providers select stages with
githash:stage entries in the 'services' parameter (a bare githash matches every stage).
"""
import uuid

from conftest import _make_git_service_repo

STAGES = [
    {"name": "gpu", "displayname": "Segmentation (GPU)"},
    {"name": "cpu", "displayname": "Post-processing"},
]


def _register(server, admin, provider_name, stages):
    service_name = "test-svc-" + uuid.uuid4().hex[:12]
    repo_dir = _make_git_service_repo(
        server, service_name=service_name, extra={"stages": stages}
    )
    return admin.post(
        server.base_url + "/api/admin/providers/%s/services" % provider_name,
        data={"repo": repo_dir, "ref": "main"},
    )


def _service(server, admin, provider_name, stages=STAGES):
    r = _register(server, admin, provider_name, stages)
    assert r.status_code == 200, r.text
    return r.text.strip()


def _ready_ticket(server, consumer, githash):
    r = consumer.post(server.base_url + "/api/tickets", data={"githash": githash})
    ticket_id = int(r.text.strip())
    r = consumer.post(
        server.base_url + "/api/tickets/%d/status" % ticket_id, data={"status": "ready"}
    )
    assert r.status_code == 200, r.text
    return ticket_id


def _claim(server, sess, provider_name, services, code="default", timeout=None):
    data = {"services": services, "provider": provider_name, "code": code}
    if timeout is not None:
        data["timeout"] = str(timeout)
    r = sess.post(server.base_url + "/api/pro/services/claims?format=json", data=data)
    assert r.status_code == 200, r.text
    rows = r.json()["result"] if r.text.strip() not in ("", "None") else []
    return rows[0] if rows else None


def _advance(server, sess, ticket_id):
    return sess.post(
        server.base_url + "/api/pro/tickets/%d/status" % ticket_id, data={"status": "ready"}
    )


def _detail(server, consumer, ticket_id):
    r = consumer.get(server.base_url + "/api/tickets/%d/detail" % ticket_id)
    assert r.status_code == 200, r.text
    return r.json()["result"]


def _expire(server, ticket_id):
    conn = server.db()
    try:
        conn.execute(
            "update claim_history set expires = strftime('%s','now') - 1 "
            "where id = (select max(id) from claim_history where ticket_id = ?)",
            (ticket_id,),
        )
        conn.commit()
    finally:
        conn.close()


def test_invalid_stages_rejected(server, admin, provider_setup):
    _, provider_name, _, _ = provider_setup
    for stages in [
        {"gpu": {}},
        [{"displayname": "no name"}],
        [{"name": "a:b"}],
        [{"name": "gpu"}, {"name": "gpu"}],
    ]:
        r = _register(server, admin, provider_name, stages)
        assert r.status_code == 400, stages
        assert "Invalid stages" in r.text


def test_two_stage_lifecycle(server, consumer, admin, provider_setup):
    provider_sess, provider_name, _, _ = provider_setup
    githash = _service(server, admin, provider_name)
    base = server.base_url
    ticket_id = _ready_ticket(server, consumer, githash)
    assert _detail(server, consumer, ticket_id)["stage"] == "gpu"

    # Available: one line per service and stage; stage column only on request in CSV
    r = provider_sess.post(base + "/api/pro/services/available", data={"services": githash})
    assert r.text.strip().split(",")[-1] == "1"
    r = provider_sess.post(
        base + "/api/pro/services/available", data={"services": githash, "with_stage": "1"}
    )
    assert r.text.strip().split(",")[-2:] == ["1", "gpu"]
    r = provider_sess.post(
        base + "/api/pro/services/available", data={"services": githash + ":cpu"}
    )
    assert r.text.strip() == ""

    # A CPU worker finds nothing; a GPU worker claims the ticket and learns the stage
    assert _claim(server, provider_sess, provider_name, githash + ":cpu") is None
    row = _claim(server, provider_sess, provider_name, githash + ":gpu", code="gpu1")
    assert row == {"id": ticket_id, "service_githash": githash, "status": "claimed", "stage": "gpu"}

    # CSV claim output only has the stage column on request
    ticket2 = _ready_ticket(server, consumer, githash)
    r = provider_sess.post(
        base + "/api/pro/services/claims",
        data={"services": githash, "provider": provider_name, "code": "x", "with_stage": "1"},
    )
    assert r.text.strip() == "%d,%s,claimed,gpu" % (ticket2, githash)

    # Stage 1 uploads results and reports progress within the stage
    payload = b"stage one output"
    r = provider_sess.post(
        base + "/api/pro/tickets/%d/files/results" % ticket_id,
        files={"myfile": ("seg.nii.gz", payload, "application/octet-stream")},
    )
    assert r.text == "success"
    provider_sess.post(
        base + "/api/pro/tickets/%d/progress" % ticket_id,
        data={"chunk_start": 0, "chunk_end": 1, "progress": 0.5},
    )
    assert _detail(server, consumer, ticket_id)["progress"] == 0.25

    # Move to the next stage
    r = _advance(server, provider_sess, ticket_id)
    assert r.status_code == 200, r.text
    assert r.text.strip() == "ready"
    d = _detail(server, consumer, ticket_id)
    assert (d["status"], d["stage"]) == ("ready", "cpu")

    # The stage 1 claim no longer gives access to the ticket
    r = provider_sess.get(base + "/api/pro/tickets/%d/files/input" % ticket_id)
    assert r.status_code == 400

    # A GPU worker does not get it again; a CPU worker does
    assert _claim(server, provider_sess, provider_name, githash + ":gpu") is None
    row = _claim(server, provider_sess, provider_name, githash + ":cpu", code="cpu1")
    assert (row["id"], row["stage"]) == (ticket_id, "cpu")

    # Stage 2 reads stage 1's results; its own results area starts empty
    r = provider_sess.get(base + "/api/pro/tickets/%d/files/stages/gpu" % ticket_id)
    assert r.status_code == 200
    assert r.text.strip() == "0,seg.nii.gz"
    r = provider_sess.get(base + "/api/pro/tickets/%d/files/stages/gpu/0" % ticket_id)
    assert r.content == payload
    r = provider_sess.get(base + "/api/pro/tickets/%d/files/results" % ticket_id)
    assert r.text.strip() == ""

    # The current or a later stage has no stage results
    r = provider_sess.get(base + "/api/pro/tickets/%d/files/stages/cpu" % ticket_id)
    assert r.status_code == 400
    r = provider_sess.get(base + "/api/pro/tickets/%d/files/stages/nope" % ticket_id)
    assert r.status_code == 400

    # Progress of stage 2 maps to the second half
    provider_sess.post(
        base + "/api/pro/tickets/%d/progress" % ticket_id,
        data={"chunk_start": 0, "chunk_end": 1, "progress": 0.5},
    )
    assert _detail(server, consumer, ticket_id)["progress"] == 0.75

    # There is no stage after the last one
    assert _advance(server, provider_sess, ticket_id).status_code == 400

    r = provider_sess.post(
        base + "/api/pro/tickets/%d/status" % ticket_id, data={"status": "success"}
    )
    assert r.text.strip() == "success"
    assert _detail(server, consumer, ticket_id)["progress"] == 1.0


def test_unknown_stage_in_query(server, admin, provider_setup):
    provider_sess, provider_name, single_githash, _ = provider_setup
    githash = _service(server, admin, provider_name)
    for services in [githash + ":nope", single_githash + ":gpu"]:
        r = provider_sess.post(
            server.base_url + "/api/pro/services/available", data={"services": services}
        )
        assert r.status_code == 400, services
        r = provider_sess.post(
            server.base_url + "/api/pro/services/claims",
            data={"services": services, "provider": provider_name},
        )
        assert r.status_code == 400, services


def test_single_service_claim_with_stage(server, consumer, admin, provider_setup):
    provider_sess, provider_name, _, _ = provider_setup
    githash = _service(server, admin, provider_name)
    ticket_id = _ready_ticket(server, consumer, githash)
    url = server.base_url + "/api/pro/services/%s/claims" % githash
    r = provider_sess.post(url, data={"provider": provider_name, "stage": "cpu"})
    assert int(r.text.strip()) == -1
    r = provider_sess.post(url, data={"provider": provider_name, "stage": "gpu"})
    assert int(r.text.strip()) == ticket_id
    r = provider_sess.post(url, data={"provider": provider_name, "stage": "nope"})
    assert r.status_code == 400


def test_stale_job_cannot_take_next_stage(server, consumer, admin, provider_setup):
    provider_sess, provider_name, _, _ = provider_setup
    githash = _service(server, admin, provider_name)
    ticket_id = _ready_ticket(server, consumer, githash)
    renew_url = server.base_url + "/api/pro/tickets/%d/claim" % ticket_id

    # Job A is queued for stage 1 under a temporary claim, which lapses
    _claim(server, provider_sess, provider_name, githash, code="A", timeout=60)
    _expire(server, ticket_id)

    # Worker B does stage 1 and moves the ticket on
    assert _claim(server, provider_sess, provider_name, githash, code="B")["id"] == ticket_id
    assert _advance(server, provider_sess, ticket_id).status_code == 200

    # Job A starts: it was queued for stage 1, so it must not take the stage 2 ticket
    r = provider_sess.post(renew_url, data={"provider": provider_name, "code": "A"})
    assert r.status_code == 400

    # A job that never claimed it may still take it directly
    r = provider_sess.post(renew_url, data={"provider": provider_name, "code": "C"})
    assert r.status_code == 200, r.text


def test_retry_returns_to_first_stage(server, consumer, admin, provider_setup):
    provider_sess, provider_name, _, _ = provider_setup
    githash = _service(server, admin, provider_name)
    base = server.base_url
    ticket_id = _ready_ticket(server, consumer, githash)

    _claim(server, provider_sess, provider_name, githash)
    provider_sess.post(
        base + "/api/pro/tickets/%d/files/results" % ticket_id,
        files={"myfile": ("a.txt", b"a", "text/plain")},
    )
    assert _advance(server, provider_sess, ticket_id).status_code == 200
    _claim(server, provider_sess, provider_name, githash)
    r = provider_sess.post(
        base + "/api/pro/tickets/%d/status" % ticket_id, data={"status": "failed"}
    )
    assert r.text.strip() == "failed"

    r = consumer.get(base + "/api/tickets/%d/retry" % ticket_id)
    assert r.status_code == 200, r.text
    d = _detail(server, consumer, ticket_id)
    assert (d["status"], d["stage"]) == ("ready", "gpu")

    # Stage 1 starts over without the old stage results
    _claim(server, provider_sess, provider_name, githash)
    assert _advance(server, provider_sess, ticket_id).status_code == 200
    _claim(server, provider_sess, provider_name, githash)
    r = provider_sess.get(base + "/api/pro/tickets/%d/files/stages/gpu" % ticket_id)
    assert r.text.strip() == ""


def test_single_stage_service_cannot_advance(server, consumer, provider_setup):
    provider_sess, provider_name, githash, _ = provider_setup
    ticket_id = _ready_ticket(server, consumer, githash)
    assert _detail(server, consumer, ticket_id)["stage"] is None
    _claim(server, provider_sess, provider_name, githash)
    assert _advance(server, provider_sess, ticket_id).status_code == 400
