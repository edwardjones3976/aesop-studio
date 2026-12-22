"""Make one Desk Code call outside the Studio server process, which stays standard-library only.

Usage: python -I desk_code_worker.py <folder that holds desk_code_app>
One JSON request on stdin, one JSON answer on stdout: the first reply and the final receipt, both unchecked.
comparison.submit decides whether they can be trusted. No retry.
"""
import json
import sys
import uuid


def main() -> None:
    job = json.load(sys.stdin.buffer)
    sys.path.insert(0, sys.argv[1])
    from desk_code_app.room_client import RoomMcpClient
    client = RoomMcpClient(identity=job["identity"], chat_id=job["chat_id"])
    try:
        client.initialize()
        client.initialized()
        response = client.call_tool("room_code", {"lang": "js", "code": job["code"], "idempotency_key": job["request"]})
        execution = str(uuid.UUID(response["execution_id"]))
        receipt = client.call_tool("room_code_status", {"execution_id": execution})
    finally:
        client.close()
    print(json.dumps({"response": response, "receipt": receipt}))


if __name__ == "__main__":
    main()
