"""Runs inside the API container: performs each request with each credential and prints the
HTTP status codes. test_data_plane.py prepends a line that sets ``ARGS`` (credentials stay out
of argv)."""

import json

import httpx


def run(args):  # type: ignore[no-untyped-def]
    mine, other = args["mine"], args["other"]
    point = {"points": [{"id": 1, "vector": [1.0, 0.0], "payload": {"workspace_id": "a"}}]}
    query = {"query": [1.0, 0.0], "limit": 1}
    index = {"field_name": "workspace_id", "field_schema": "keyword"}
    alias = {"actions": [{"create_alias": {"collection_name": mine, "alias_name": "x"}}]}
    new = {"vectors": {"size": 2, "distance": "Cosine"}}
    operations = {
        "list": ("GET", "/collections", None),
        "read": ("POST", f"/collections/{mine}/points/query", query),
        "scroll": ("POST", f"/collections/{mine}/points/scroll", {"limit": 1}),
        "upsert": ("PUT", f"/collections/{mine}/points?wait=true", point),
        "delete_points": ("POST", f"/collections/{mine}/points/delete?wait=true", {"points": [9]}),
        "index": ("PUT", f"/collections/{mine}/index?wait=true", index),
        "read_other": ("POST", f"/collections/{other}/points/query", query),
        "upsert_other": ("PUT", f"/collections/{other}/points?wait=true", point),
        "create": ("PUT", "/collections/created", new),
        "alias": ("POST", "/collections/aliases", alias),
        "update_params": ("PATCH", f"/collections/{mine}", {"params": {"on_disk_payload": True}}),
        "full_snapshot": ("POST", "/snapshots", None),
        "drop_other": ("DELETE", f"/collections/{other}", None),
        "drop": ("DELETE", f"/collections/{mine}", None),
    }
    out = {}
    with httpx.Client(base_url="http://qdrant:6333", timeout=20) as http:
        admin = {"api-key": args["admin"]}
        for name in (mine, other):
            http.delete(f"/collections/{name}", headers=admin)
            http.put(f"/collections/{name}", json=new, headers=admin).raise_for_status()
            http.put(
                f"/collections/{name}/points?wait=true", json=point, headers=admin
            ).raise_for_status()
        with open("/run/secrets/patramiq_qdrant_api_key") as f:
            credentials = {**args["credentials"], "mounted": f.read()}
        for who, key in credentials.items():
            headers = {"api-key": key} if key else {}
            out[who] = {
                op: http.request(method, path, json=body, headers=headers).status_code
                for op, (method, path, body) in operations.items()
            }
        listed = http.get("/collections", headers={"api-key": credentials["mounted"]}).json()
        out["visible"] = [c["name"] for c in listed["result"]["collections"]]
        # Last: the positive control destroys both collections.
        out["admin"] = {
            op: http.request(method, path, json=body, headers=admin).status_code
            for op, (method, path, body) in operations.items()
        }
        http.delete("/collections/created", headers=admin)
    return out


print(json.dumps(run(globals()["ARGS"])))
