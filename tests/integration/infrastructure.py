"""Opt-in infrastructure tests. Run this file explicitly with pytest."""

import http.client
import json
import os
import re
import secrets
import subprocess
import sys
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from uuid import uuid4

import httpx
import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PROJECT_LABEL = "com.docker.compose.project"
SECRET_ACCESS = {
    "db": {"db_admin_password"},
    "db-setup": {"db_admin_password", "db_migrator_password", "db_app_password"},
    "migrate": {"db_migrator_password"},
    "app": {"db_app_password"},
    "nginx": set(),
}
SECRET_VARIABLES = {
    "db_admin_password": "DASHBOARD_DB_PASSWORD_FILE",
    "db_migrator_password": "DASHBOARD_DB_MIGRATOR_PASSWORD_FILE",
    "db_app_password": "DASHBOARD_DB_APP_PASSWORD_FILE",
}


class CommandFailed(RuntimeError):
    pass


class Infrastructure:
    def __init__(self, directory: Path) -> None:
        self.project = f"dashboard-it-{uuid4().hex}"
        self.env = {
            name: value
            for name, value in os.environ.items()
            if not name.upper().startswith("COMPOSE_")
        }
        self.passwords = {name: secrets.token_hex(32) for name in SECRET_VARIABLES}
        for name, variable in SECRET_VARIABLES.items():
            path = directory / name
            path.write_bytes(self.passwords[name].encode("ascii") + b"\n")
            if os.name != "nt":
                path.chmod(0o444)
            self.env[variable] = str(path)

        env_file = directory / "compose.env"
        env_file.touch()
        self.compose_args = (
            "docker", "compose", "--env-file", str(env_file),
            "--project-name", self.project, "--profile", "setup",
            "--profile", "migrations", "-f", str(ROOT / "compose.yaml"),
        )

    def command(
        self, *args: str, stdin: str | None = None, timeout: int = 120
    ) -> str:
        try:
            result = subprocess.run(
                args, env=self.env, cwd=ROOT, input=stdin, timeout=timeout,
                capture_output=True, encoding="utf-8", errors="replace", check=False,
            )
        except subprocess.TimeoutExpired:
            raise CommandFailed(f"{args[0]} exceeded its {timeout}s timeout") from None
        if result.returncode:
            output = self.redact(result.stdout + "\n" + result.stderr).strip()
            raise CommandFailed(f"{args[0]} exited with {result.returncode}\n{output}")
        return self.redact(result.stdout).strip()

    def redact(self, output: str) -> str:
        for password in self.passwords.values():
            output = output.replace(password, "[redacted]")
        return output

    def compose(
        self, *args: str, stdin: str | None = None, timeout: int = 120
    ) -> str:
        return self.command(
            *self.compose_args, "-f", str(HERE / "compose.yaml"), *args,
            stdin=stdin, timeout=timeout,
        )

    def validate_config(self) -> None:
        base = json.loads(self.command(*self.compose_args, "config", "--format", "json"))
        config = json.loads(self.compose("config", "--format", "json"))
        assert config["name"] == self.project
        assert set(config["services"]) == set(SECRET_ACCESS)
        for source in (base, config):
            for service in ("db", "app"):
                assert not source["services"][service].get("ports"), service
        for service, expected_secrets in SECRET_ACCESS.items():
            spec = config["services"][service]
            assert not spec.get("container_name")
            assert not spec.get("network_mode")
            mounted_secrets = {item["source"] for item in spec.get("secrets", [])}
            assert mounted_secrets == expected_secrets
            if "build" in spec:
                assert "image" not in spec
        assert [
            mount["source"]
            for mount in config["services"]["db"]["volumes"]
            if mount["type"] == "volume" and mount["target"] == "/var/lib/postgresql/data"
        ] == ["pgdata"]
        ports = config["services"]["nginx"]["ports"]
        assert len(ports) == 1
        assert ports[0]["host_ip"] == "127.0.0.1"
        assert ports[0].get("published") in (None, "0")
        for kind in ("networks", "volumes"):
            for name, spec in config[kind].items():
                assert not spec.get("external")
                assert spec["name"] == f"{self.project}_{name}"
        for name in SECRET_VARIABLES:
            assert Path(config["secrets"][name]["file"]) == Path(
                self.env[SECRET_VARIABLES[name]]
            )

    def resources(self, kind: str) -> list[str]:
        selector = f"label={PROJECT_LABEL}={self.project}"
        if kind == "container":
            args = ("ls", "--all", "--quiet", "--no-trunc", "--filter", selector)
        elif kind == "network":
            args = ("ls", "--no-trunc", "--format", "{{.ID}}", "--filter", selector)
        elif kind == "volume":
            args = ("ls", "--quiet", "--filter", selector)
        else:
            args = (
                "ls", "--format", "{{.Repository}}:{{.Tag}}",
                "--filter", f"reference={self.project}-*",
            )
        return self.command("docker", kind, *args).splitlines()

    def inspect(self, kind: str, resource: str, expression: str) -> str:
        return self.command("docker", kind, "inspect", "--format", expression, resource)

    def anonymous_volumes(self, container: str) -> list[str]:
        mounts = json.loads(self.inspect("container", container, "{{json .Mounts}}"))
        anonymous = []
        for mount in mounts:
            if mount["Type"] != "volume":
                continue
            name = mount["Name"]
            labels = json.loads(self.inspect("volume", name, "{{json .Labels}}")) or {}
            if labels.get(PROJECT_LABEL) == self.project:
                continue
            if (
                PROJECT_LABEL in labels
                or "com.docker.volume.anonymous" not in labels
                or not re.fullmatch(r"[0-9a-f]{64}", name)
            ):
                raise CommandFailed("Refusing to remove a container with an unverified volume")
            attached = self.command(
                "docker", "container", "ls", "--all", "--quiet", "--no-trunc",
                "--filter", f"volume={name}",
            )
            if attached.splitlines() != [container]:
                raise CommandFailed("Refusing to remove a shared anonymous volume")
            anonymous.append(name)
        return anonymous

    def cleanup(self) -> None:
        errors: list[Exception] = []
        for kind in ("container", "network", "volume", "image"):
            try:
                resources = self.resources(kind)
            except CommandFailed as error:
                errors.append(error)
                continue
            for resource in resources:
                try:
                    label_source = ".Labels" if kind in ("network", "volume") else ".Config.Labels"
                    owner = self.inspect(
                        kind, resource, f'{{{{index {label_source} "{PROJECT_LABEL}"}}}}'
                    )
                    if owner != self.project:
                        raise CommandFailed(f"Refusing to remove {kind} with a different owner")
                    anonymous = self.anonymous_volumes(resource) if kind == "container" else []
                    flags = ("--force", "--volumes") if kind == "container" else ()
                    self.command("docker", kind, "rm", *flags, resource)
                    for name in anonymous:
                        remaining = self.command(
                            "docker", "volume", "ls", "--quiet", "--filter", f"name={name}"
                        )
                        if name in remaining.splitlines():
                            raise CommandFailed("Anonymous test volume was not removed")
                except CommandFailed as error:
                    errors.append(error)
        if errors:
            raise ExceptionGroup(f"Cleanup failed for {self.project}", errors)
        self.assert_empty()

    def assert_empty(self) -> None:
        for kind in ("container", "network", "volume", "image"):
            assert not self.resources(kind), f"{kind} resources found for {self.project}"

    def sql(self, query: str) -> str:
        return self.compose(
            "exec", "-T", "db", "psql", "-XAtw", "-v", "ON_ERROR_STOP=1",
            "-U", "dashboard_admin", "-d", "dashboard", "-c", query,
        )

    def database_probe(self, service: str, action: str) -> None:
        if service == "migrate":
            args = ("run", "-T", "--no-deps", "--entrypoint", "python", service)
        else:
            args = ("exec", "-T", service, "python")
        script = (HERE / "database_probe.py").read_text(encoding="utf-8")
        self.compose(*args, "-", service, action, stdin=script)


@contextmanager
def isolated_project() -> Iterator[Infrastructure]:
    with TemporaryDirectory(prefix="dashboard-it-") as directory:
        project = Infrastructure(Path(directory))
        project.validate_config()
        project.assert_empty()
        try:
            yield project
        finally:
            project.cleanup()
            print(f"Verified cleanup for {project.project}")


def prepare_database(project: Infrastructure) -> None:
    project.compose("up", "-d", "--wait", "--wait-timeout", "90", "db")
    assert project.sql(
        "SELECT (SELECT count(*) FROM pg_roles WHERE rolname IN "
        "('dashboard_app', 'dashboard_migrator')), "
        "to_regnamespace('dashboard_migrations') IS NULL"
    ) == "0|t"

    role_state = (
        "SELECT oid, rolname, rolcanlogin FROM pg_roles WHERE rolname IN "
        "('dashboard_app', 'dashboard_migrator') ORDER BY rolname"
    )
    project.compose("run", "-T", "--no-deps", "db-setup")
    first_setup = project.sql(role_state)
    assert [row.split("|")[1:] for row in first_setup.splitlines()] == [
        ["dashboard_app", "t"], ["dashboard_migrator", "t"]
    ]
    project.compose("run", "-T", "--no-deps", "db-setup")
    assert project.sql(role_state) == first_setup
    assert project.sql(
        "SELECT to_regclass('dashboard_migrations.alembic_version') IS NULL"
    ) == "t"


def apply_migrations(project: Infrastructure) -> None:
    project.compose("build", "migrate", timeout=600)
    for _ in range(2):
        project.compose("run", "-T", "--no-deps", "migrate")
        project.database_probe("migrate", "head")


def start_stack(project: Infrastructure) -> None:
    project.compose("build", "app", "nginx", timeout=600)
    project.compose("up", "-d", "--wait", "--wait-timeout", "90", "nginx")


@pytest.fixture(scope="session")
def infrastructure() -> Iterator[Infrastructure]:
    with isolated_project() as project:
        yield project


@pytest.fixture(scope="session")
def database(infrastructure: Infrastructure) -> Infrastructure:
    prepare_database(infrastructure)
    return infrastructure


@pytest.fixture(scope="session")
def migrated(database: Infrastructure) -> Infrastructure:
    apply_migrations(database)
    return database


@pytest.fixture(scope="session")
def stack(migrated: Infrastructure) -> Infrastructure:
    start_stack(migrated)
    return migrated


@pytest.fixture
def browser_stack() -> Iterator[Infrastructure]:
    with isolated_project() as project:
        prepare_database(project)
        apply_migrations(project)
        start_stack(project)
        yield project


@pytest.fixture(scope="session")
def probe_table(stack: Infrastructure) -> Infrastructure:
    stack.database_probe("migrate", "create-fixture")
    return stack


def test_clean_bootstrap_and_repeatable_migrations(migrated: Infrastructure) -> None:
    assert migrated.sql(
        "SELECT pg_get_userbyid(nspowner) FROM pg_namespace "
        "WHERE nspname = 'dashboard_migrations'"
    ) == "dashboard_migrator"


def test_database_crud(probe_table: Infrastructure) -> None:
    probe_table.database_probe("app", "crud")


def test_database_rollback(probe_table: Infrastructure) -> None:
    probe_table.database_probe("app", "rollback")


@pytest.mark.parametrize("action", ["create", "alter", "drop", "truncate", "migration-schema"])
def test_database_permission_denied(probe_table: Infrastructure, action: str) -> None:
    probe_table.database_probe("app", action)


def test_secret_mounts_and_unpublished_ports(stack: Infrastructure) -> None:
    checked = set()
    for container in stack.resources("container"):
        service = stack.inspect(
            "container", container, '{{index .Config.Labels "com.docker.compose.service"}}'
        )
        mounts = json.loads(stack.inspect("container", container, "{{json .Mounts}}"))
        actual = set()
        for mount in mounts:
            destination = mount["Destination"]
            assert destination != "/run/secrets"
            if destination.startswith("/run/secrets/"):
                assert not mount["RW"]
                actual.add(destination.removeprefix("/run/secrets/"))
        assert actual == SECRET_ACCESS[service], service
        checked.add(service)
        if service in ("app", "db"):
            mode = stack.inspect("container", container, "{{.HostConfig.NetworkMode}}")
            bindings = stack.inspect("container", container, "{{json .HostConfig.PortBindings}}")
            ports = stack.inspect("container", container, "{{json .NetworkSettings.Ports}}")
            assert mode != "host" and not json.loads(bindings)
            assert not any((json.loads(ports) or {}).values())
    assert checked == set(SECRET_ACCESS)


def test_nginx_health(stack: Infrastructure) -> None:
    host, port = stack.compose("port", "nginx", "8080").rsplit(":", 1)
    assert host == "127.0.0.1"
    connection = http.client.HTTPConnection(host, int(port), timeout=5)
    try:
        connection.request("GET", "/health")
        response = connection.getresponse()
        assert response.status == 200
        assert response.getheader("Server", "").startswith("nginx")
        assert json.loads(response.read(1024)) == {"status": "ok"}
    finally:
        connection.close()
    if os.environ.get("DASHBOARD_INTEGRATION_FAIL_AFTER_START") == "1":
        pytest.fail("Intentional failure after startup to verify resource cleanup")


def test_command_diagnostics_redact_passwords(infrastructure: Infrastructure) -> None:
    with pytest.raises(CommandFailed) as error:
        infrastructure.command(
            sys.executable, "-c",
            "import sys; lines = sys.stdin.readlines(); "
            "sys.stdout.writelines(lines); sys.stderr.writelines(lines); sys.exit(1)",
            stdin="\n".join(infrastructure.passwords.values()),
        )
    message = str(error.value)
    assert message.count("[redacted]") == 2 * len(SECRET_VARIABLES)
    assert not any(password in message for password in infrastructure.passwords.values())


def test_profile_migration_creates_only_persisted_fields(migrated: Infrastructure) -> None:
    columns = migrated.sql(
        "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'user_profile' "
        "ORDER BY ordinal_position"
    )
    assert columns.splitlines() == ["id|smallint|NO", "birth_date|date|NO", "interests|ARRAY|NO"]


def test_profile_lifecycle_through_nginx(stack: Infrastructure) -> None:
    address = stack.compose("port", "nginx", "8080")
    assert address.startswith("127.0.0.1:")
    first = {"birth_date": "2000-01-01", "interests": ["  Reading ", "Cycling"]}
    second = {"birth_date": "2001-01-01", "interests": ["Music"]}
    updated = {"birth_date": "1999-01-01", "interests": []}
    today = datetime.now(UTC).date()

    with httpx.Client(base_url=f"http://{address}", trust_env=False, timeout=5) as client:
        assert client.get("/profile").status_code == 404
        assert client.put("/profile", json=updated).status_code == 404

        barrier = Barrier(2, timeout=5)

        def create(payload: dict[str, str | list[str]]) -> httpx.Response:
            barrier.wait()
            return client.post("/profile", json=payload)

        with ThreadPoolExecutor(max_workers=2) as executor:
            responses = list(executor.map(create, (first, second)))
        assert sorted(response.status_code for response in responses) == [201, 409]

        winner, expected = (
            (responses[0], first) if responses[0].status_code == 201 else (responses[1], second)
        )
        birth_date = expected["birth_date"]
        interests = expected["interests"]
        assert isinstance(birth_date, str) and isinstance(interests, list)
        assert winner.headers["cache-control"] == "no-store"
        assert winner.json() == {
            "birth_date": birth_date,
            "interests": [interest.strip() for interest in interests],
            "age": today.year - int(birth_date[:4]),
            "zodiac_sign": "capricorn",
        }
        read = client.get("/profile")
        assert read.status_code == 200
        assert read.headers["cache-control"] == "no-store"
        assert read.json() == winner.json()

        invalid_update = client.put(
            "/profile",
            json={"birth_date": "2002-03-12", "interests": [{"nested": "private-test-value"}]},
        )
        assert invalid_update.status_code == 422
        assert invalid_update.headers["cache-control"] == "no-store"
        assert invalid_update.json() == {"detail": "Invalid profile data"}

        future_birth_date = client.put(
            "/profile", json={"birth_date": "9999-12-31", "interests": []}
        )
        assert future_birth_date.status_code == 422
        assert future_birth_date.json() == {"detail": "Birth date cannot be in the future"}
        assert client.get("/profile").json() == winner.json()

        response = client.put("/profile", json=updated)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {
            **updated,
            "age": today.year - 1999,
            "zodiac_sign": "capricorn",
        }
        assert client.get("/profile").json() == response.json()
    assert stack.sql("SELECT count(*) FROM public.user_profile") == "1"


@pytest.fixture
def habit_client(stack: Infrastructure) -> Iterator[httpx.Client]:
    address = stack.compose("port", "nginx", "8080")
    assert address.startswith("127.0.0.1:")

    def pace_requests(_request: httpx.Request) -> None:
        # Respect the production Nginx rate of ten requests per second across tests.
        time.sleep(0.11)

    with httpx.Client(
        base_url=f"http://{address}", trust_env=False, timeout=5,
        event_hooks={"request": [pace_requests]},
    ) as client:
        yield client


def concurrent_requests(
    client: httpx.Client, *requests: tuple[str, str]
) -> list[httpx.Response]:
    barrier = Barrier(len(requests), timeout=5)

    def send(request: tuple[str, str]) -> httpx.Response:
        method, path = request
        barrier.wait()
        return client.request(method, path)

    with ThreadPoolExecutor(max_workers=len(requests)) as executor:
        return list(executor.map(send, requests))


def test_habit_lifecycle_through_nginx(stack: Infrastructure, habit_client: httpx.Client) -> None:
    response = habit_client.post("/habits", json={"name": " Reading ", "description": "Daily"})
    assert response.status_code == 201
    first = response.json()
    assert first == {"id": first["id"], "name": "Reading", "description": "Daily"}
    response = habit_client.post("/habits", json={"name": " Walking "})
    assert response.status_code == 201
    second = response.json()
    path = f"/habits/{first['id']}"
    detail = habit_client.get(path)
    assert detail.status_code == 200 and detail.json() == first
    edited = habit_client.put(path, json={"name": "Read a book", "description": None})
    assert edited.status_code == 200
    first = edited.json()
    assert first == {"id": first["id"], "name": "Read a book", "description": None}

    completion = f"{path}/completions/2000-01-02"
    marks = concurrent_requests(habit_client, ("PUT", completion), ("PUT", completion))
    assert all(mark.status_code == 204 and not mark.content for mark in marks)
    assert habit_client.put(f"{path}/completions/2000-01-01").status_code == 204
    assert habit_client.put(f"{path}/completions/1999-12-31").status_code == 204
    future = habit_client.put(f"{path}/completions/9999-12-31")
    assert future.status_code == 422
    assert future.json() == {"detail": "Completion date cannot be in the future"}

    daily = habit_client.get("/habits", params={"date": "2000-01-02", "limit": 1})
    assert daily.status_code == 200
    assert daily.headers["cache-control"] == "no-store"
    assert daily.json() == {
        "date": "2000-01-02",
        "items": [{**first, "completed": True}],
        "next_after_id": first["id"],
    }
    next_day_page = habit_client.get(
        "/habits", params={"date": "2000-01-02", "after_id": first["id"], "limit": 1}
    )
    assert next_day_page.status_code == 200
    assert next_day_page.json() == {
        "date": "2000-01-02",
        "items": [{**second, "completed": False}],
        "next_after_id": None,
    }
    future_day = habit_client.get("/habits", params={"date": "9999-12-31"})
    assert future_day.status_code == 200
    assert all(not item["completed"] for item in future_day.json()["items"])

    period = {"start_date": "2000-01-01", "end_date": "2000-01-02"}
    history = habit_client.get("/habits/history", params={**period, "limit": 1})
    assert history.status_code == 200
    assert history.json() == {
        **period,
        "items": [{**first, "completed_dates": ["2000-01-01", "2000-01-02"]}],
        "next_after_id": first["id"],
    }
    next_history = habit_client.get(
        "/habits/history", params={**period, "after_id": first["id"], "limit": 1}
    )
    assert next_history.status_code == 200
    assert next_history.json() == {
        **period,
        "items": [{**second, "completed_dates": []}],
        "next_after_id": None,
    }
    too_long = habit_client.get(
        "/habits/history", params={"start_date": "2000-01-01", "end_date": "2001-01-01"}
    )
    assert too_long.status_code == 422
    assert stack.sql(
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
        "WHERE conrelid = 'public.habit_completions'::regclass AND contype = 'p'"
    ) == "PRIMARY KEY (habit_id, completed_on)"

    assert habit_client.delete(completion).status_code == 204
    assert habit_client.delete(completion).status_code == 204
    day_after_unmark = habit_client.get("/habits", params={"date": "2000-01-02"})
    assert day_after_unmark.status_code == 200
    assert day_after_unmark.json()["items"] == [
        {**first, "completed": False}, {**second, "completed": False}
    ]
    assert stack.sql("SELECT count(*) FROM public.habit_completions") == "2"
    assert habit_client.delete(path).status_code == 204
    assert habit_client.get(path).status_code == 404
    assert stack.sql("SELECT count(*) FROM public.habit_completions") == "0"
    assert habit_client.delete(f"/habits/{second['id']}").status_code == 204


def test_habit_request_limit_through_nginx(habit_client: httpx.Client) -> None:
    body = b'{"name":"Streamed habit"}'

    def chunks(size: int) -> Iterator[bytes]:
        yield body.ljust(8192)
        yield b" " * (size - 8192)

    headers = {"Content-Type": "application/json"}
    rejected = habit_client.post("/habits", headers=headers, content=chunks(16 * 1024 + 1))
    assert "content-length" not in rejected.request.headers
    assert rejected.request.headers["transfer-encoding"] == "chunked"
    assert rejected.status_code == 413

    accepted = habit_client.post("/habits", headers=headers, content=chunks(16 * 1024))
    assert "content-length" not in accepted.request.headers
    assert accepted.status_code == 201
    assert habit_client.delete(f"/habits/{accepted.json()['id']}").status_code == 204


def test_habit_delete_racing_with_mark(stack: Infrastructure, habit_client: httpx.Client) -> None:
    for _ in range(3):
        created = habit_client.post("/habits", json={"name": "Concurrent habit"})
        assert created.status_code == 201
        path = f"/habits/{created.json()['id']}"
        completion = f"{path}/completions/2000-01-01"
        removed, marked = concurrent_requests(
            habit_client, ("DELETE", path), ("PUT", completion)
        )
        assert removed.status_code == 204
        assert marked.status_code in {204, 404}
        assert habit_client.put(completion).status_code == 404
    assert stack.sql("SELECT count(*) FROM public.habit_completions") == "0"


def test_news_refresh_and_cached_catalogue(stack: Infrastructure) -> None:
    stack.compose("exec", "-T", "app", "python", "-", stdin=(HERE / "news_probe.py").read_text())
    address = stack.compose("port", "nginx", "8080")
    with httpx.Client(base_url=f"http://{address}", trust_env=False, timeout=5) as client:
        response = client.get("/news", params={"limit": 1})
        assert response.status_code == 200
        assert response.json()["mode"] == "empty"
        assert response.headers["cache-control"] == "no-store"


def test_adaptation_concurrency_and_retention(stack: Infrastructure) -> None:
    script = (HERE / "adaptation_probe.py").read_text(encoding="utf-8")
    stack.compose("exec", "-T", "app", "python", "-", stdin=script)


def test_recommendations_and_feedback_through_nginx(stack: Infrastructure) -> None:
    ids = stack.sql(
        "WITH inserted AS (INSERT INTO public.news_articles "
        "(title, source, url, canonical_url, category, published_at) VALUES "
        "('Synthetic first', 'NASA', 'https://www.nasa.gov/ranking-1', "
        "'https://www.nasa.gov/ranking-1', 'technology', TIMESTAMPTZ '2024-01-01 00:00:00Z'), "
        "('Synthetic second', 'CERN', 'https://home.cern/ranking-2', "
        "'https://home.cern/ranking-2', 'science', TIMESTAMPTZ '2024-01-02 00:00:00Z') "
        "RETURNING id) SELECT id FROM inserted ORDER BY id"
    ).splitlines()
    address = stack.compose("port", "nginx", "8080")
    with httpx.Client(base_url=f"http://{address}", trust_env=False, timeout=5) as client:
        original = client.get("/news/recommendations").json()["items"]
        assert len(original) == 2
        initial = {item["id"]: item["reason"]["base_weight"] for item in original}
        path = f"/news/{ids[0]}/feedback"
        response = client.put(path, json={"feedback": "interesting"})
        assert response.status_code == 200 and response.json()["applied"]
        assert client.put(path, json={"feedback": "not_interesting"}).status_code == 409
        ranked = client.get("/news/recommendations", params={"limit": 2})
        assert ranked.status_code == 200
        first, second = ranked.json()["items"]
        assert first["score"] >= second["score"]
        voted = next(item for item in (first, second) if str(item["id"]) == ids[0])
        assert voted["reason"]["adaptation_weight"] == 1
        assert voted["score"] == initial[voted["id"]] + 1
        assert client.delete("/news/adaptation").status_code == 204
        restored = client.get("/news/recommendations").json()["items"]
        assert restored == original
    stack.sql(
        "DELETE FROM public.news_articles WHERE canonical_url IN "
        "('https://www.nasa.gov/ranking-1', 'https://home.cern/ranking-2')"
    )


def test_entertainment_persists_across_app_restart(stack: Infrastructure) -> None:
    address = stack.compose("port", "nginx", "8080")
    base_url = f"http://{address}"
    today = datetime.now(UTC).date()
    tarot_path = f"/entertainment/tarot/{today}"
    stack.sql("INSERT INTO public.tarot_draws VALUES (DATE '2000-01-01', 5)")
    with httpx.Client(base_url=base_url, trust_env=False, timeout=5) as client:
        if client.get("/profile").status_code == 404:
            assert client.post(
                "/profile", json={"birth_date": "2000-01-01", "interests": []}
            ).status_code == 201
        affirmation = client.get("/entertainment/affirmation")
        horoscope = client.get("/entertainment/horoscope")
        assert affirmation.status_code == horoscope.status_code == 200
        assert horoscope.json()["entertainment"] is True
        assert client.put(f"/entertainment/tarot/{today - timedelta(days=91)}").status_code == 422
        assert client.put(f"/entertainment/tarot/{today + timedelta(days=2)}").status_code == 422
        legacy = client.put("/entertainment/tarot/2000-01-01")
        assert legacy.status_code == 200 and legacy.json()["card_id"] == 5
        assert client.get(tarot_path).status_code == 404
        first, second = concurrent_requests(client, ("PUT", tarot_path), ("PUT", tarot_path))
        assert first.status_code == second.status_code == 200
        assert first.json() == second.json()
        assert first.json()["entertainment"] is True
        assert 1 <= first.json()["card_id"] <= 22
        for _ in range(3):
            roll = client.post("/entertainment/dice")
            assert roll.status_code == 200
            assert 1 <= roll.json()["value"] <= 6

    stack.compose("restart", "app")
    stack.compose("up", "-d", "--wait", "--wait-timeout", "90", "app")
    with httpx.Client(base_url=base_url, trust_env=False, timeout=5) as client:
        reread = client.get(tarot_path)
        assert reread.status_code == 200 and reread.json() == first.json()
        for path, original in (
            ("/entertainment/affirmation", affirmation),
            ("/entertainment/horoscope", horoscope),
        ):
            current = client.get(path)
            assert current.status_code == 200
            if current.json()["date"] == original.json()["date"]:
                assert current.json() == original.json()
    assert stack.sql("SELECT count(*) FROM public.tarot_draws") == "2"


def test_local_http_through_nginx(stack: Infrastructure) -> None:
    address = stack.compose("port", "nginx", "8080")
    origin = f"http://{address}"
    with httpx.Client(base_url=origin, trust_env=False, timeout=5) as client:
        assert client.get("/health", headers={"Host": "outside.test"}).status_code == 400
        for other_origin in ("null", f"https://{address}", "http://localhost:8080", "http://127.0.0.1"):
            assert client.post(
                "/entertainment/dice", headers={"Origin": other_origin}
            ).status_code == 403
        assert client.post(
            "/entertainment/dice", headers={"Origin": origin, "Sec-Fetch-Site": "same-origin"}
        ).status_code == 200
        assert client.post("/entertainment/dice").status_code == 200


def test_runtime_container_limits(stack: Infrastructure) -> None:
    expected = {
        "app": ("10001:10001", 256, 1_000_000_000),
        "nginx": ("101:101", 128, 500_000_000),
    }
    for service, (user, memory, cpu) in expected.items():
        container = stack.compose("ps", "-q", service)
        host = json.loads(stack.inspect("container", container, "{{json .HostConfig}}"))
        assert stack.inspect("container", container, "{{.Config.User}}") == user
        assert host["ReadonlyRootfs"] and not host["Privileged"]
        assert host["CapDrop"] == ["ALL"]
        assert "no-new-privileges:true" in host["SecurityOpt"]
        assert host["PidsLimit"] == 64
        assert host["Memory"] == memory * 1024 * 1024
        assert host["NanoCpus"] == cpu


@pytest.mark.skipif(
    os.environ.get("DASHBOARD_LIVE_RSS_SMOKE") != "1", reason="requires live external RSS"
)
def test_live_rss_through_nginx(stack: Infrastructure) -> None:
    address = stack.compose("port", "nginx", "8080")
    with httpx.Client(base_url=f"http://{address}", trust_env=False, timeout=10) as client:
        refreshed = client.post("/news/refresh", json={})
        assert refreshed.status_code == 200
        assert "ok" in refreshed.json()["sources"].values(), refreshed.json()["sources"]
        page = client.get("/news")
        assert page.status_code == 200
        assert page.json()["mode"] == "fresh"
        assert page.json()["items"]


def test_dashboard_through_nginx(stack: Infrastructure) -> None:
    address = stack.compose("port", "nginx", "8080")
    with httpx.Client(base_url=f"http://{address}", trust_env=False, timeout=5) as client:
        page = client.get("/")
        assert page.status_code == 200 and "AURA · Personal Hub" in page.text
        policy = page.headers["content-security-policy"]
        assert "unsafe-inline" not in policy and "unsafe-eval" not in policy
        assert page.headers["cache-control"] == "no-store"
        for url in (
            "/static/css/dashboard.css", "/static/js/dashboard.js",
            "/static/vendor/htmx-2.0.10.min.js", "/ui/calendar", "/ui/news",
            "/ui/profile", "/ui/horoscope", "/ui/tarot",
        ):
            assert client.get(url).status_code == 200, url
        assert client.get("/static/aura-reference.png").status_code == 404
    stack.compose(
        "exec", "-T", "app", "sh", "-ec",
        "test ! -e /srv/dashboard/aura-reference.png; "
        "test ! -e /srv/dashboard/app/assets/dashboard.css; "
        "if command -v node || command -v tailwindcss; then exit 1; fi",
    )


@pytest.mark.skipif(
    os.environ.get("DASHBOARD_FRONTEND_BROWSER") != "1",
    reason="requires a local Chromium browser and Node.js for the test driver",
)
def test_dashboard_in_browser(browser_stack: Infrastructure) -> None:
    browser_stack.sql(
        "INSERT INTO public.news_articles (title, source, url, canonical_url, category, published_at) "
        "VALUES "
        "('Тестовая публикация A', 'NASA', 'https://www.nasa.gov/ui-fixture-a',"
        " 'https://www.nasa.gov/ui-fixture-a', 'technology', now() - interval '1 day'), "
        "('Тестовая публикация B', 'ESA', 'https://www.esa.int/ui-fixture-b',"
        " 'https://www.esa.int/ui-fixture-b', 'space', now()), "
        "('Тестовая публикация C', 'CERN', 'https://home.cern/ui-fixture-c',"
        " 'https://home.cern/ui-fixture-c', 'science', now() - interval '2 days')"
    )
    browser_stack.sql(
        """UPDATE public.news_refresh_state SET outcomes =
           '{"nasa":"ok","esa":"ok","cern":"unavailable"}', last_success_at = now()"""
    )
    address = browser_stack.compose("port", "nginx", "8080")
    browser_stack.command(
        "node", str(HERE / "dashboard_browser.mjs"), f"http://{address}",
        str(ROOT / ".frontend-build" / "review-test-screenshots"), timeout=150,
    )
