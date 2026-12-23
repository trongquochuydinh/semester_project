#!/usr/bin/env python3
"""Build and run the warehouse application on the local Minikube cluster."""

import argparse
import secrets
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PROFILE = "inventory-local"
KUBECTL = ("kubectl", "--context", PROFILE, "-n", "inventory")


def run(*command, **kwargs):
    return subprocess.run(command, cwd=ROOT, check=True, text=True, **kwargs).stdout


def check_ports(ports):
    for port in ports:
        try:
            connection = socket.create_connection(("localhost", port), timeout=1)
        except ConnectionRefusedError:
            continue
        connection.close()
        raise RuntimeError(
            f"Local port {port} is in use. If this project's Compose stack is using it, "
            "rerun with --stop-compose. Otherwise free the port and try again."
        )


def create_database_secret():
    secret_name = "inventory-secrets"
    existing_secret = run(
        *KUBECTL, "get", "secret", secret_name, "--ignore-not-found", "-o", "name",
        capture_output=True,
    )
    if existing_secret.strip():
        return

    existing_volume = run(
        *KUBECTL, "get", "pvc", "data-db-0", "--ignore-not-found", "-o", "name",
        capture_output=True,
    )
    if existing_volume.strip():
        raise RuntimeError(
            "The PostgreSQL volume already exists. Restore the inventory-secrets Secret "
            "with its original DB_PASSWORD before running the app."
        )

    keys = ("DB_PASSWORD", "JWT_SECRET", "FLASK_SECRET_KEY")
    values = "".join(f"{key}={secrets.token_hex(32)}\n" for key in keys)
    run(*KUBECTL, "create", "secret", "generic", secret_name, "--from-env-file=/dev/stdin", input=values)


def deploy(adminer):
    run("minikube", "start", "-p", PROFILE, "--driver=docker", "--nodes=1", "--keep-context")
    run("minikube", "-p", PROFILE, "image", "build", "-f", "api/Dockerfile", "-t", "inventory-api:local", ".")
    run("minikube", "-p", PROFILE, "image", "build", "-f", "web_app/Dockerfile", "-t", "inventory-web:local", ".")

    run(*KUBECTL, "apply", "-f", "k8s/namespace.yaml")
    seed_config = run(
        *KUBECTL, "create", "configmap", "inventory-db-init", "--from-file=schema.sql=db/schema.sql",
        "--dry-run=client", "-o", "yaml", capture_output=True,
    )
    run(*KUBECTL, "apply", "-f", "-", input=seed_config)
    create_database_secret()

    if (ROOT / "k8s/.env").is_file():
        oauth_secret = run(
            *KUBECTL, "create", "secret", "generic", "inventory-github", "--from-env-file=k8s/.env",
            "--dry-run=client", "-o", "yaml", capture_output=True,
        )
        run(*KUBECTL, "apply", "--server-side", "-f", "-", input=oauth_secret)

    existing_apps = run(
        *KUBECTL, "get", "deployment", "api", "web", "--ignore-not-found", "-o", "name",
        capture_output=True,
    ).splitlines()
    run(*KUBECTL, "apply", "-f", "k8s/")
    if existing_apps:
        run(*KUBECTL, "rollout", "restart", *existing_apps)
    workloads = ["statefulset/db", "deployment/api", "deployment/web"]
    if adminer:
        run(*KUBECTL, "apply", "-f", "k8s/optional/adminer.yaml")
        workloads.append("deployment/adminer")
    for workload in workloads:
        run(*KUBECTL, "rollout", "status", workload, "--timeout=180s")


def forward_services(services):
    forwards = {}
    try:
        for service, port in services.items():
            forwards[service] = subprocess.Popen(
                [*KUBECTL, "port-forward", "--address=localhost", f"svc/{service}", f"{port}:{port}"],
                cwd=ROOT,
            )
        while True:
            for service, process in forwards.items():
                status = process.poll()
                if status is not None:
                    raise RuntimeError(f"The {service} port forward exited with status {status}.")
            time.sleep(0.5)
    finally:
        for process in forwards.values():
            if process.poll() is None:
                process.terminate()
        for process in forwards.values():
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def stop_on_sigterm(signum, _frame):
    raise SystemExit(128 + signum)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adminer", action="store_true", help="also run Adminer at http://localhost:8080")
    parser.add_argument(
        "--stop-compose", action="store_true", help="stop this project's Compose stack before forwarding ports",
    )
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, stop_on_sigterm)
    services = {"web": 8000, "api": 8500}
    if args.adminer:
        services["adminer"] = 8080

    try:
        if not args.stop_compose:
            check_ports(services.values())
        deploy(args.adminer)
        if args.stop_compose:
            run("docker", "compose", "stop")
        check_ports(services.values())

        print("Opening the local port forwards. Press Ctrl-C to stop them.", flush=True)
        print("Web app http://localhost:8000/  |  API docs http://localhost:8500/docs", flush=True)
        if args.adminer:
            print("Adminer http://localhost:8080/", flush=True)
        forward_services(services)
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        detail = getattr(error, "stderr", None)
        print(f"Minikube launcher failed: {detail.strip() if detail else error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
