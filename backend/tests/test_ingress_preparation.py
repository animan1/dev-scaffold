from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


def test_saved_tls_mode_selects_the_production_verification_url(tmp_path: Path) -> None:
    root = Path(os.environ.get("REPO_DIR", Path(__file__).resolve().parents[2]))
    private = tmp_path / "prod.env"
    private.write_text(
        'HOST_INGRESS="0"\nLOCAL_TLS="1"\nHOST_INGRESS_PORT="18080"\n'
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
        check=True,
    )
    assert private.read_text() == (
        'HOST_INGRESS=0\nLOCAL_TLS=1\nHOST_INGRESS_PORT=18080\nOTHER_SETTING="keep this"\n'
    )
    command = ["make", "--dry-run", f"PROD_ENV_FILE={private}", "verify-prod"]
    output = subprocess.check_output(command, cwd=root, text=True)
    assert "https://127.0.0.1:18443/api/healthz" in output
    overridden = subprocess.check_output([*command, "HOST_INGRESS=1"], cwd=root, text=True)
    assert "https://127.0.0.1/api/healthz" in overridden


@pytest.mark.parametrize(
    ("existing", "override", "answer", "port"),
    [
        ("", "", "19080", "19080"),
        ("", "", "", "18080"),
        ("", "19081", None, "19081"),
        ("19082", "", None, "19082"),
        ("19082", "19081", None, "19082"),
        ("", "", None, ""),
        ("", "", "65536", ""),
    ],
)
def test_prepare_ingress_port_saves_only_missing_configuration(
    tmp_path: Path, existing: str, override: str, answer: str | None, port: str
) -> None:
    root = Path(os.environ.get("REPO_DIR", Path(__file__).resolve().parents[2]))
    private = tmp_path / "prod.env"
    initial = f"HOST_INGRESS_PORT={existing}\n" if existing else "OTHER_SETTING=keep\n"
    private.write_text(initial)
    docker = tmp_path / "docker"
    docker.write_text('#!/bin/sh\ncat "$PROD_ENV_FILE"\n')
    docker.chmod(0o755)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import runpy,sys; runpy.run_path(sys.argv[1])['prepare_ingress_port']"
            "(path=sys.argv[2],override=sys.argv[3],interactive=sys.argv[4]=='1')",
            str(root / "scripts/validate_prod_config.py"),
            str(private),
            override,
            "1" if answer is not None else "0",
        ],
        input=f"{answer}\n" if answer is not None else "",
        text=True,
        capture_output=True,
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "PROD_ENV_FILE": str(private),
        },
    )
    assert (result.returncode == 0) == (answer != "65536"), result.stderr
    assert ("[18080]" in result.stdout) == (answer is not None)
    addition = f"\nHOST_INGRESS_PORT={port}\n" if port and not existing else ""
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
        text=True,
        capture_output=True,
    )
    assert (result.returncode == 0) is accepted
    assert "private" not in result.stdout + result.stderr
    assert "secret" not in result.stdout + result.stderr
