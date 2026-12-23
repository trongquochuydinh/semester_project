"""Exercise the local Minikube deployment using its seeded test data."""

import json
import re
import subprocess
from contextlib import contextmanager
from http.cookiejar import CookieJar
from urllib.request import (
    HTTPCookieProcessor,
    HTTPRedirectHandler,
    ProxyHandler,
    Request,
    build_opener,
)
from uuid import uuid4


KUBECTL = ["kubectl", "--context", "inventory-local", "-n", "inventory"]


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def kubectl(*args):
    result = subprocess.run(
        [*KUBECTL, *args], check=True, stdout=subprocess.PIPE, text=True, timeout=180
    )
    return result.stdout.strip()


@contextmanager
def forward_web_service():
    with subprocess.Popen(
        [
            *KUBECTL,
            "port-forward",
            "--address=127.0.0.1",
            "--pod-running-timeout=15s",
            "svc/web",
            ":8000",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    ) as forward:
        try:
            line = forward.stdout.readline().strip()
            binding = re.fullmatch(r"Forwarding from 127\.0\.0\.1:(\d+) -> 8000", line)
            if not binding:
                raise RuntimeError(f"Could not forward the Minikube web Service: {line}")
            yield f"http://127.0.0.1:{binding[1]}"
        finally:
            forward.terminate()
            forward.wait(timeout=5)


def request(client, base_url, path, payload=None):
    headers = {"Host": "localhost:8000"}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    http_request = Request(f"{base_url}{path}", data=data, headers=headers)
    with client.open(http_request, timeout=10) as response:
        if response.headers.get_content_type() == "application/json":
            return json.load(response)
        return response.status


def main():
    with forward_web_service() as base_url:
        cookies = CookieJar()
        client = build_opener(ProxyHandler({}), RejectRedirects(), HTTPCookieProcessor(cookies))
        status = request(client, base_url, "/")
        assert status == 200
        login = request(client, base_url, "/login", {
            "identifier": "manager", "password": "manager",
        })
        assert login["success"] and login["user"]["username"] == "manager" and list(cookies)

        try:
            item_name = f"Minikube smoke {uuid4().hex[:12]}"
            created = request(client, base_url, "/items/create", {
                "name": item_name, "price": "1.25", "quantity": 2,
            })
            assert created["success"]

            uid = kubectl("get", "pod/db-0", "-o", "jsonpath={.metadata.uid}")
            kubectl("rollout", "restart", "statefulset/db")
            kubectl("rollout", "status", "statefulset/db", "--timeout=150s")
            new_uid = kubectl("get", "pod/db-0", "-o", "jsonpath={.metadata.uid}")
            assert uid and new_uid and new_uid != uid, "PostgreSQL Pod was not replaced"

            results = request(client, base_url, "/items/paginate", {
                "filters": {"name": item_name},
            })
            assert any(row["name"] == item_name for row in results["data"])
        finally:
            status = request(client, base_url, "/logout")
            assert status == 200 and not list(cookies)

        print(f"Seeded login, item creation, PostgreSQL replacement, and logout passed ({item_name}).")


if __name__ == "__main__":
    main()
