from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(shutil.which("docker") is None, reason="Needs Docker Compose client")
def test_prepare_dev_persists_the_profile_used_by_bare_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = Path(os.environ.get("REPO_DIR", Path(__file__).resolve().parents[2]))
    private = tmp_path / "dev.env"
    command = ["make", "--no-print-directory", f"DEV_ENV_FILE={private}"]
    for profile in ("react-vite", "server-rendered-django"):
        subprocess.run(
            [*command, "prepare-dev", f"EXTRA_ARGS=--profile {profile}"],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
        )
        assert [
            line
            for line in private.read_text().splitlines()
            if line.startswith("SCAFFOLD_PROFILE=")
        ] == [f"SCAFFOLD_PROFILE={profile}"]
        output = subprocess.check_output([*command, "--dry-run", "setup"], cwd=root, text=True)
        assert " build\n" in output
        assert "pull --ignore-buildable --policy missing" in output
        assert ("profiles/server-rendered-django/compose.yml" in output) == (
            profile == "server-rendered-django"
        )


def test_saved_tls_mode_selects_the_production_verification_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(os.environ.get("REPO_DIR", Path(__file__).resolve().parents[2]))
    private = tmp_path / "prod.env"
    private.write_text(
        'VERIFY_ROUTE=https\nHTTPS_PORT=18443\nHTTPS_CA=deploy/nginx/certs/server.crt\nHOST_INGRESS="0"\nLOCAL_TLS="1"\nHTTP_PORT="18080"\n'
        'RELEASE_REVISION=local\nRELEASE_IMAGE_PREFIX=local/app\nOTHER_SETTING="keep this"\n'
    )
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import runpy,sys; runpy.run_path(sys.argv[1])['prepare_tls_mode']('1','0',path=sys.argv[2])",
            str(root / "scripts/validate_prod_config.py"),
            str(private),
        ],
        cwd=root / "scripts",
        check=True,
    )
    assert private.read_text() == (
        'VERIFY_ROUTE=https\nHTTPS_PORT=18443\nHTTPS_CA=deploy/nginx/certs/server.crt\nHOST_INGRESS=0\nLOCAL_TLS=1\nHTTP_PORT=18080\nOTHER_SETTING="keep this"\n'
    )
    curl = tmp_path / "curl"
    curl.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        "  *http://127.0.0.1:18080/api/healthz) printf 301 ;;\n"
        '  *http://127.0.0.1:18080/) echo "Location: https://127.0.0.1:18443/" ;;\n'
        '  */admin) echo "Location: /admin/" ;;\n'
        '  */admin/) echo "Location: /admin/login/?next=/admin/" ;;\n'
        '  */admin/login/) echo "Set-Cookie: csrftoken=abc; Secure" ;;\n'
        "  *) echo '<main id=\"root\">dev-scaffold</main>' ;;\n"
        "esac\n"
    )
    curl.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    command = ["make", f"PROD_ENV_FILE={private}", "verify-prod"]
    output = subprocess.check_output(command, cwd=root, text=True)
    assert "https://127.0.0.1:18443/api/healthz" in output
    private.write_text(private.read_text().replace("HTTPS_CA=deploy/nginx/certs/server.crt\n", ""))
    missing_ca = subprocess.run(command, cwd=root, capture_output=True, text=True, check=False)
    assert missing_ca.returncode != 0
    assert "Missing HTTPS_CA" in missing_ca.stderr
    private.write_text(private.read_text().replace("HOST_INGRESS=0", "HOST_INGRESS=1"))
    overridden = subprocess.check_output(command, cwd=root, text=True)
    assert "https://127.0.0.1/api/healthz" in overridden


@pytest.mark.parametrize(
    ("existing", "answer", "port"),
    [
        ("", "19080", "19080"),
        ("", "", "18080"),
        ("19082", None, "19082"),
        ("", None, "18080"),
        ("", "65536", ""),
    ],
)
def test_prepare_http_port_saves_only_missing_configuration(
    tmp_path: Path, existing: str, answer: str | None, port: str
) -> None:
    root = Path(os.environ.get("REPO_DIR", Path(__file__).resolve().parents[2]))
    private = tmp_path / "prod.env"
    initial = f"HTTP_PORT={existing}\n" if existing else "OTHER_SETTING=keep\n"
    private.write_text(initial)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import runpy,sys; tools=runpy.run_path(sys.argv[1]); "
            "saved=tools['normalize_prod_make_inputs'](sys.argv[2]); "
            "tools['prepare_http_port'](path=sys.argv[2],port=saved.get('HTTP_PORT',''),"
            "interactive=sys.argv[3]=='1')",
            str(root / "scripts/validate_prod_config.py"),
            str(private),
            "1" if answer is not None else "0",
        ],
        input=f"{answer}\n" if answer is not None else "",
        cwd=root / "scripts",
        text=True,
        capture_output=True,
    )
    assert (result.returncode == 0) == (answer != "65536"), result.stderr
    assert ("[18080]" in result.stdout) == (answer is not None)
    addition = f"\nHTTP_PORT={port}\n" if port and not existing else ""
    assert private.read_text() == initial + addition


@pytest.mark.parametrize("service", ["nginx", "web"])
@pytest.mark.parametrize(
    "binding,port,hosts,csrf,public,accepted",
    [
        ("127.0.0.1", "18080", "api.example", "", "api.example", True),
        ("127.0.0.1", "18080", "api.example", "https://*.client.example:8443", "", True),
        ("::1", "18080", ".example", "https://frontend.example", "api.example", True),
        ("127.0.0.1", "18080", "[::1]", "https://[::1]", "[::1]", True),
        ("0.0.0.0", "18080", "api.example", "", "", False),
        ("127.0.0.1", "0", "api.example", "", "", False),
        ("127.0.0.1", "18080", "https://api.example", "", "", False),
        ("127.0.0.1", "18080", "api.example", "", "other.example", False),
        ("127.0.0.1", "18080", "api.example", "http://api.example", "", False),
        ("127.0.0.1", "18080", "api.example", "https://api.example/path", "", False),
        ("127.0.0.1", "18080", "api.example", "https://private:secret@api.example", "", False),
    ],
)
def test_ingress_contract_for_both_origin_services(
    service: str,
    binding: str,
    port: str,
    hosts: str,
    csrf: str,
    public: str,
    accepted: bool,
) -> None:
    root = Path(os.environ.get("REPO_DIR", Path(__file__).resolve().parents[2]))
    config = {
        "services": {
            service: {
                "ports": [
                    {"host_ip": binding, "published": port, "protocol": "tcp"},
                ]
            }
        }
    }
    application = {"DJANGO_ALLOWED_HOSTS": hosts, "DJANGO_CSRF_TRUSTED_ORIGINS": csrf}
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import json,runpy,sys; runpy.run_path(sys.argv[1])['validate_ingress']"
            "(*json.load(sys.stdin),public_host=sys.argv[2])",
            str(root / "scripts/validate_prod_config.py"),
            public,
        ],
        input=json.dumps([config, application]),
        cwd=root / "scripts",
        text=True,
        capture_output=True,
    )
    assert (result.returncode == 0) is accepted
    assert "private" not in result.stdout + result.stderr
    assert "secret" not in result.stdout + result.stderr


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
@pytest.mark.parametrize("backup_profile", ["none", "immutable-backup"])
def test_prepare_ephemeral_updates_ingress_and_reuses_valid_certificate(
    tmp_path: Path, profile: str, backup_profile: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = Path(os.environ.get("REPO_DIR", Path(__file__).resolve().parents[2]))
    private = tmp_path / "ephemeral.env"
    example = tmp_path / "example.env"
    defaults = (root / "deploy/.env.ephemeral.example").read_text()
    example.write_text(
        defaults.replace("HTTP_PORT=18082", "HTTP_PORT=28082").replace(
            "HTTPS_PORT=18445", "HTTPS_PORT=28445"
        )
        + "HOST_INGRESS_HOST=tenant.example\n"
    )
    command = [
        "make",
        "prepare-ephemeral",
        "EPHEMERAL_COMPOSE_PROJECT=tenant-ephemeral",
        f"EPHEMERAL_ENV_FILE={private}",
        f"PREPARE_EXAMPLE={example}",
    ]
    profile_args = f"--profile {profile} --backup-profile {backup_profile}"
    subprocess.run(
        [*command, f"EXTRA_ARGS={profile_args} --host-ingress 1"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    assert not (tmp_path / "certs/server.crt").exists()
    subprocess.run(
        [*command, f"EXTRA_ARGS={profile_args} --host-ingress 0"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    inputs = dict(line.split("=", 1) for line in private.read_text().splitlines() if line)
    assert inputs["VERIFY_ROUTE"] == "origin"
    assert inputs["SCAFFOLD_PROFILE"] == profile
    assert inputs["SCAFFOLD_BACKUP_PROFILE"] == backup_profile
    assert "RELEASE_FILE" not in inputs
    assert inputs["HOST_INGRESS"] == "0"
    assert inputs["HTTP_PORT"] == "28082"
    assert inputs["HTTPS_PORT"] == "28445"
    assert inputs["COMPOSE_PROJECT_NAME"] == "tenant-ephemeral"
    assert inputs["APPLICATION_SOURCE"] == "release"
    assert inputs["REQUIRE_RELEASE_VALIDATION"] == "0"
    assert Path(inputs["DEPLOYMENT_STATE_PATH"].strip('"')).is_dir()
    assert inputs["DJANGO_CSRF_TRUSTED_ORIGINS"] == "https://tenant.example"
    assert Path(inputs["BACKUP_PUBLICATION_PATH"]).stat().st_mode & 0o7777 == 0o2770

    certificate = Path(inputs["HTTPS_CA"])
    certificate_before = certificate.stat()
    cert_subject = subprocess.check_output(
        ["openssl", "x509", "-in", str(certificate), "-noout", "-subject"], text=True
    )
    assert "tenant.example" in cert_subject
    subprocess.run(
        [*command, f"EXTRA_ARGS={profile_args}"], cwd=root, check=True, capture_output=True
    )
    assert "HOST_INGRESS=1\n" in private.read_text()
    assert certificate.stat().st_mtime_ns == certificate_before.st_mtime_ns
