"""Shared HTTP probes for scaffold lifecycle commands."""

import subprocess
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class HttpClient:
    url: str
    host: str | None = None
    ca: str | None = None
    forwarded_https: bool = False
    follow_https: bool = False
    resolve: str | None = None

    @classmethod
    def from_settings(cls, settings, *, raw_origin=False):
        if settings.route == "local-http" or raw_origin:
            return cls(f"http://127.0.0.1:{settings.http_port}", host=settings.host)
        if settings.host_ingress:
            if settings.route == "origin":
                return cls(
                    f"http://127.0.0.1:{settings.http_port}",
                    host=settings.host,
                    forwarded_https=True,
                )
            return cls(
                f"https://{settings.host}",
                follow_https=True,
                ca=settings.ca,
                resolve=f"{settings.host}:443:127.0.0.1" if settings.ca else None,
            )
        return cls(
            f"https://127.0.0.1:{settings.https_port}",
            host=settings.host if settings.route == "origin" else None,
            ca=settings.ca,
            follow_https=settings.route == "https",
        )

    def command(self, path, *flags, fail=True):
        args = ["curl", "-fsS" if fail else "-sS"]
        if self.host:
            args.extend(("-H", f"Host: {self.host}"))
        if self.forwarded_https:
            args.extend(("-H", "X-Forwarded-Proto: https"))
        if self.resolve:
            args.extend(("--resolve", self.resolve))
        if self.ca:
            args.extend(("--cacert", str(Path(self.ca).expanduser())))
        if self.follow_https:
            args.extend(("--proto", "=https", "--proto-redir", "=https", "-L"))
        return [*args, *flags, self.url + path]

    def check(self, path):
        subprocess.run(self.command(path), stdout=subprocess.DEVNULL, check=True)

    def body(self, path):
        return subprocess.check_output(self.command(path), text=True)

    def headers(self, path):
        return subprocess.check_output(self.command(path, "-D", "-", "-o", "/dev/null"), text=True)

    def status(self, path):
        return subprocess.check_output(
            self.command(path, "-o", "/dev/null", "-w", "%{http_code}", fail=False), text=True
        )

    def wait(self):
        path = "/api/healthz"
        print(f"Waiting for backend on {self.url}{path} ...", flush=True)
        for attempt in range(60):
            if subprocess.run(self.command(path), stdout=subprocess.DEVNULL).returncode == 0:
                print("Backend is up", flush=True)
                return
            if attempt < 59:
                time.sleep(1)
        raise ValueError("Backend did not become ready in time")
