"""Run the built image on loopback and verify CPU/RAM limits and PNG handling."""

import argparse
import base64
import json
import secrets
import subprocess
import time
from http.cookiejar import CookieJar
from urllib.error import HTTPError, URLError
from urllib.request import HTTPCookieProcessor, Request, build_opener


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def check_service(base, container):
    browser = build_opener(HTTPCookieProcessor(CookieJar()))
    deadline = time.monotonic() + 30
    while True:
        try:
            with browser.open(base + "/account/me", timeout=3) as response:
                assert json.load(response)["user"] is None
            break
        except (URLError, TimeoutError, ConnectionError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.25)

    try:
        with browser.open(base + "/config", timeout=3):
            raise AssertionError("Configuration was available before login")
    except HTTPError as error:
        with error:
            assert error.code == 401, error.code

    def post(path, fields):
        request = Request(base + path, data=json.dumps(fields).encode(),
                          headers={"Content-Type": "application/json"})
        with browser.open(request, timeout=15) as response:
            return json.load(response)

    admin = {"username": "container-admin", "password": secrets.token_urlsafe(24)}
    subprocess.run(["docker", "exec", "-i", container, "python", "init_admin.py",
                    admin["username"], "--password-stdin"],
                   input=(admin["password"] + "\n").encode(), check=True)
    administrator = post("/account/login", admin)["user"]
    assert administrator["role"] == "admin", administrator
    for path, mime in [("/admin", "text/html"), ("/admin.css", "text/css"),
                       ("/admin.js", "text/javascript"), ("/accountSession.js", "text/javascript")]:
        with browser.open(base + path, timeout=3) as asset:
            assert asset.headers.get_content_type() == mime and asset.read(), path
    credentials = {"username": "container-smoke", "password": secrets.token_urlsafe(24)}
    created = post("/admin/accounts", {**credentials, "permissions": ["single"]})["user"]
    post("/account/logout", {})
    user = post("/account/login", credentials)["user"]
    assert created == user and user["role"] == "user", user

    browser.addheaders.append(("X-Account-Id", str(user["id"])))
    with browser.open(base + "/config", timeout=3) as response:
        config = json.load(response)
    assert config["cpu_threads"] == 1, config
    assert config["queue"]["min_free_mb"] == 64, config

    # A one-pixel red RGBA PNG, so the smoke test needs no host dependencies.
    source = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
                              "AAAADUlEQVR4nGP4z8DwHwAFAAH/iZk9HQAAAABJRU5ErkJggg==")
    request = Request(base + "/cutout/manual", data=b"[]\n" + source,
                      headers={"Content-Type": "application/octet-stream"})
    with browser.open(request, timeout=15) as result:
        assert result.headers.get_content_type() == "image/png"
        assert result.read()[:24] == source[:24]  # PNG signature and IHDR dimensions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image")
    parser.add_argument("--port", type=int, default=18765)
    args = parser.parse_args()
    port = str(args.port)
    container = docker("create", "--cpus=1", "--memory=512m", "--memory-swap=512m",
                       "-p", f"127.0.0.1:{port}:{port}", args.image, "--port", port,
                       "--cpu-threads", "8", "--min-free-mb", "64")
    try:
        docker("start", container)
        check_service(f"http://127.0.0.1:{port}", container)
        remaining = int(docker("exec", container, "python", "-c",
                               "from preview_queue import available_memory_mb; print(available_memory_mb())"))
        assert 0 < remaining < 512, f"Available memory {remaining} MiB exceeds the container budget"
        print(f"PNG request passed with one CPU and {remaining} MiB available within a 512 MiB limit.")
    except Exception:
        print(docker("logs", container))
        raise
    finally:
        docker("rm", "-f", container)


if __name__ == "__main__":
    main()
