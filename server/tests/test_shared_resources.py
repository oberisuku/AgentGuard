from fastapi.testclient import TestClient

from app.spaces import create_app
from test_spaces import headers


def test_cross_member_mount_registration_and_resource_leases(tmp_path):
    bootstrap = "bootstrap-" + "b" * 40
    with TestClient(create_app(tmp_path, bootstrap)) as api:
        group = api.post("/space/bootstrap", headers=headers(bootstrap), json={
            "name": "Team", "kind": "organization", "manager_name": "Owner"}).json()
        admin = headers(group["tokens"]["web"])
        assert api.put("/space/policy", headers=admin, json={
            "manager_approval": False, "manager_rollback": False, "report_body": True}).status_code == 200
        a = api.post("/space/members", headers=admin, json={"name": "A"}).json()
        b = api.post("/space/members", headers=admin, json={"name": "B"}).json()
        assert api.get("/space/resources", headers=headers(a["tokens"]["web"])).status_code == 403
        store = api.post("/space/resources", headers=admin, json={
            "name": "Reports", "case_sensitive": False}).json()["id"]
        for member, os_family, root in ((a, "windows", "Z:/"), (b, "posix", "/mnt/team")):
            draft = api.post("/space/workspaces/register", headers=headers(member["tokens"]["exec"]),
                             json={"session_id": "chat", "runtime_id": "runtime",
                                   "client_os": os_family, "workspace_root": root}).json()
            owner = headers(group["tokens"]["web"], member["member_id"])
            assert api.post("/space/workspaces/" + draft["workspace_id"] + "/approve", headers=owner).status_code == 200
            assert api.post("/space/workspaces/register", headers=headers(member["tokens"]["exec"]),
                            json={"session_id": "chat", "runtime_id": "runtime",
                                  "client_os": os_family, "workspace_root": root}).json()["state"] == "ready"
        with (
            api.websocket_connect("/ws/agent?token=" + a["tokens"]["exec"]) as first,
            api.websocket_connect("/ws/agent?token=" + b["tokens"]["exec"]) as second,
        ):
            for ws, os_family, root in ((first, "windows", "Z:/"), (second, "posix", "/mnt/team")):
                ws.send_json({"type": "hello", "agent": "codearts", "client_os": os_family,
                              "workspace_root": root, "host": "test-device"})
                assert ws.receive_json()["resource_identity_supported"]

            def request(ws, path, device, root=None, source=None, kind="lease_request", lease_id=None):
                evidence = {"device_key": device * 64, "resolved_path": path,
                            "mount": {"root": root, "source": source, "kind": "smb"} if root else None}
                ws.send_json({"type": kind, "path": path, "session_id": "chat",
                              "per_call": True, "mode": "write", "request_id": "request",
                              "lease_id": lease_id, "resource": evidence})
                return ws.receive_json()

            def release(ws, lease):
                ws.send_json({"type": "lease_release", "lease_id": lease["lease_id"]})
                assert ws.receive_json()["released"]

            assert request(first, "Z:/reports/Summary.docx", "a", "Z:/", "//filesrv/team")[
                "error_code"] == "E_RESOURCE_MAPPING_PENDING"
            assert request(second, "/mnt/team/reports/summary.docx", "b", "/mnt/team", "//filesrv/team")[
                "error_code"] == "E_RESOURCE_MAPPING_PENDING"
            mounts = api.get("/space/resources", headers=admin).json()["mounts"]
            assert len(mounts) == 2
            for mount in mounts:
                endpoint = "/space/resources/mounts/" + mount["id"] + "/approve"
                assert api.post(endpoint, headers=headers(a["tokens"]["exec"]),
                                json={"share_id": store}).status_code == 403
                assert api.post(endpoint, headers=admin, json={"share_id": store}).status_code == 200

            held = request(first, "Z:/reports/Summary.docx", "a", "Z:/", "//filesrv/team")
            assert held["granted"]
            blocked = request(second, "/mnt/team/reports/summary.docx", "b", "/mnt/team", "//filesrv/team")
            assert blocked["error_code"] == "E_LEASE_CONFLICT"
            assert held["resource_identity"] == blocked["resource_identity"]
            assert request(second, '/mnt/team/reports/summary.docx', 'b')['error_code'] == 'E_RESOURCE_MOUNT_REQUIRED'
            release(first, held)
            b_task = api.get("/space/workspaces", headers=headers(b["tokens"]["web"])).json()["items"][0]
            assert api.post("/tasks/workspace-" + b_task["id"] + "/permissions",
                            headers=headers(group["tokens"]["web"], b["member_id"]),
                            json={"path": "/mnt/team/private.txt", "level": "deny",
                                  "client_os": "posix"}).status_code == 200
            denied = request(second, "/mnt/team/private.txt", "b", "/mnt/team", "//filesrv/team")
            assert not denied["granted"]
            assert denied["error_code"] == "E_RESOURCE_PERMISSION"
            held = request(second, "/mnt/team/reports/summary.docx", "b", "/mnt/team", "//filesrv/team")
            assert held["granted"]
            # Mount revocation invalidates an already acquired permission-to-start.
            mount = next(row for row in mounts if row["member_id"] == b["member_id"])
            assert api.delete("/space/resources/mounts/" + mount["id"], headers=admin).status_code == 200
            rejected = request(second, "/mnt/team/reports/summary.docx", "b", "/mnt/team", "//filesrv/team",
                               "lease_validate", held["lease_id"])
            assert not rejected["granted"]
            assert rejected["error_code"] == "E_RESOURCE_MAPPING_REVOKED"
            release(second, held)
            endpoint = '/space/resources/mounts/' + mount['id'] + '/approve'
            assert api.post(endpoint, headers=admin, json={'share_id': store, 'prefix': 'other'}).status_code == 409
            assert api.post(endpoint, headers=admin, json={'share_id': store}).status_code == 200
            # Remounting to a different source creates a new pending mapping.
            assert request(first, "Z:/reports/Summary.docx", "a", "Z:/", "//other/team")[
                "error_code"] == "E_RESOURCE_MAPPING_PENDING"

            # Separate local clones on two devices remain independent even at the same path.
            local_a = request(second, "/mnt/team/README.md", "c")
            local_b = request(second, "/mnt/team/README.md", "d")
            assert local_a["granted"] and local_b["granted"]
            assert local_a["resource_identity"] != local_b["resource_identity"]
            release(second, local_a)
            release(second, local_b)
            second.send_json({"type": "lease_request", "session_id": "chat", "path": "/mnt/team/README.md"})
            assert second.receive_json()["error_code"] == "E_RESOURCE_CLIENT_UPGRADE"

        other = api.post("/space/bootstrap", headers=headers(bootstrap), json={
            "name": "Other", "kind": "organization", "manager_name": "Owner"}).json()
        assert api.get("/space/resources", headers=headers(other["tokens"]["web"])).json()["mounts"] == []
        endpoint = "/space/resources/mounts/" + mounts[0]["id"] + "/approve"
        assert api.post(endpoint, headers=headers(other["tokens"]["web"]),
                        json={"share_id": store}).status_code == 404
