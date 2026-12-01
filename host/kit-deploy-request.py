"""Forward the protected job's short-lived GitHub identity to the local Oracle broker."""
import json
import os
from pathlib import Path
import re
import socket
import sys
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen


def request_deployment(env):
    path = Path(env["KIT_BROKER_SOCKET"])
    if not path.is_absolute() or not path.is_socket():
        raise ValueError("configure the dedicated Oracle broker Unix socket")
    sha = env["GITHUB_SHA"]
    previous = env["EXPECTED_CURRENT_CLI_SHA256"]
    audience = env["KIT_OIDC_AUDIENCE"]
    if not re.fullmatch(r"[0-9a-f]{40}", sha) or not re.fullmatch(r"[0-9a-f]{64}", previous) or not audience:
        raise ValueError("source, current version, and broker audience must be explicit")
    url = urlsplit(env["ACTIONS_ID_TOKEN_REQUEST_URL"])
    if url.scheme != "https":
        raise ValueError("GitHub job identity requires the HTTPS token endpoint")
    query = "&".join(filter(None, (url.query, urlencode({"audience": audience}))))
    req = Request(urlunsplit(url._replace(query=query)), headers={"Authorization": f"Bearer {env['ACTIONS_ID_TOKEN_REQUEST_TOKEN']}"})
    with urlopen(req, timeout=15) as response:
        token = json.load(response)["value"]
    if not isinstance(token, str) or not token or len(token) > 12000:
        raise ValueError("GitHub did not return a bounded job identity")

    with socket.socket(socket.AF_UNIX) as sock:
        # Allow the 180-minute broker limit plus its 40-minute recovery stop window.
        sock.settimeout(225 * 60)
        sock.connect(str(path))
        sock.sendall(json.dumps({"token": token, "expected_current_cli_sha256": previous}).encode() + b"\n")
        with sock.makefile("rb") as stream:
            line = stream.readline(16385)
    if not line.endswith(b"\n") or len(line) > 16384:
        raise ValueError("no complete broker reply; reconcile the host before another dispatch")
    reply = json.loads(line)
    if reply.get("ok") is not True:
        status = reply.get("error", "")
        if not isinstance(status, str) or not re.fullmatch(r"[A-Za-z0-9_ -]{1,70}", status):
            status = "unverified result"
        raise ValueError(f"Oracle broker refused the deployment: {status}")
    receipt = reply["receipt"]
    if (receipt["source_sha"] != sha or receipt["previous_cli_sha256"] != previous
            or receipt["repository"] != env["GITHUB_REPOSITORY"] or receipt["run_id"] != env["GITHUB_RUN_ID"]
            or receipt["run_attempt"] != env["GITHUB_RUN_ATTEMPT"]
            or not re.fullmatch(r"[0-9a-f]{64}", receipt["cli_sha256"])
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", receipt["image_id"])
            or not re.fullmatch(r"[A-Za-z0-9_.-]+", receipt["controller"])):
        raise ValueError("Oracle receipt does not attest the approved revision and expected previous version")
    if receipt.get("recovery", {}).get("verified") is not True:
        raise ValueError("Oracle receipt has no verified recovery snapshot")
    with open("devflow-kit-deployment.json", "x", encoding="utf-8") as out:
        json.dump(receipt, out, indent=2)
        out.write("\n")


if __name__ == "__main__":
    try:
        request_deployment(os.environ)
    except (KeyError, TypeError, ValueError) as exc:
        sys.exit(f"kit deployment request failed: {exc}")
    except OSError:
        sys.exit("kit deployment transport unavailable or interrupted; reconcile the host before another dispatch")
