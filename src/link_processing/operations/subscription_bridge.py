"""Host-owned loopback proxy and private OrbStack inference broker.

Source capsules remain inside these pipes. Only enum results leave this module;
OAuth credentials stay on the Mac and no paid API routes are enabled.
"""
import base64
from contextlib import contextmanager
from dataclasses import asdict
import json
import os
from pathlib import Path
import selectors
import shutil
import subprocess
import sys

from ..config import discover_roles
from ..contracts import PipelineError, canonical_json, strict_json
from ..review.codex_provider import CodexSessionProvider, SessionRegistration
from ..review.policy import ModelBinding, ReviewError
from ..review.provider import InferenceRequest
from ..review.stdio_provider import MAX_MESSAGE


def read_message(process, timeout):
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        if not selector.select(timeout):
            raise PipelineError("subscription-bridge-timeout")
    line = process.stdout.readline(MAX_MESSAGE + 1)
    if not line.endswith(b"\n"):
        raise PipelineError("subscription-bridge-incomplete")
    return strict_json(line, max_bytes=MAX_MESSAGE)


@contextmanager
def subscription_proxy():
    binary = shutil.which("codex-multi-auth")
    node = shutil.which("node")
    if not binary or not node:
        raise PipelineError("subscription-proxy-unavailable")
    module = Path(binary).resolve().parent.parent / "dist/lib/runtime-rotation-proxy.js"
    if not module.is_file():
        raise PipelineError("subscription-proxy-unavailable")
    # Installed, owner-selected subscription manager. No shell, agent runtime,
    # global config rewrite, browser or model-facing tools are involved.
    script = '''
import {randomBytes} from 'node:crypto';
import readline from 'node:readline';
const {startRuntimeRotationProxy}=await import(process.argv[1]);
const key=randomBytes(32).toString('hex');
const server=await startRuntimeRotationProxy({host:'127.0.0.1',port:0,
  clientApiKey:key,readApiRoutes:async()=>[],modelCapacityRetryMs:0});
process.stdout.write(JSON.stringify({base:server.baseUrl,key})+'\\n');
readline.createInterface({input:process.stdin}).on('line',async()=>{
  await server.close();process.exit(0);
});
'''
    process = subprocess.Popen([node, "--input-type=module", "-e", script, module.as_uri()],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        value = read_message(process, 30)
        # Validate the installed proxy's fixed loopback endpoint before use.
        registration = SessionRegistration(value["base"] + "/responses",
            {"Authorization": "Bearer " + value["key"], "Content-Type": "application/json",
             "Accept": "text/event-stream"}, "codex-multi-auth-runtime-proxy")
        from urllib.parse import urlsplit
        url = urlsplit(registration.endpoint)
        if url.scheme != "http" or url.hostname != "127.0.0.1" or not url.port or url.username:
            raise PipelineError("subscription-proxy-invalid-endpoint")
        yield registration
    finally:
        if process.poll() is None:
            try:
                process.stdin.write(b"close\n")
                process.stdin.flush()
                process.wait(timeout=10)
            except Exception:
                process.kill()
                process.wait()
        for stream in (process.stdin, process.stdout):
            stream.close()


def inference_request(message, roles):
    binding = ModelBinding(**message["binding"])
    expected = roles.get(binding.role)
    if (expected is None or binding.provider != "codex-subscription"
            or binding.model != expected.model or binding.reasoning_effort != expected.reasoning_effort
            or not 0 < binding.context_tokens <= expected.context_tokens
            or not 0 < message["max_output_tokens"] <= expected.max_output_tokens):
        raise PipelineError("subscription-bridge-invalid-binding")
    return InferenceRequest(message["purpose"], binding, message["instructions"],
                            base64.b64decode(message["data"], validate=True), message["schema"],
                            message["max_output_tokens"])


def evaluate_guest(orb, *, action="evaluate", urls=()):
    roles = discover_roles()
    if not {"economical", "capable", "frontier"} <= set(roles):
        raise PipelineError("subscription-model-catalog-unavailable")
    command = ('cd "$HOME/.local/share/link-processing-orbstack/project" && '
               'PATH=/opt/link-processing-tools/bin:/usr/bin:/bin '
               'flock -n ../runner.lock .venv/bin/python -u -m link_processing.operations.orbstack_review_guest')
    environment = {key: os.environ[key] for key in ("PATH", "HOME", "USER", "TMPDIR", "LANG") if key in os.environ}
    with subscription_proxy() as registration:
        process = subprocess.Popen([orb.binary, "run", "-m", orb.machine, "sh", "-c", command],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, env=environment)
        try:
            process.stdin.write(canonical_json({"roles": {key: asdict(value) for key, value in roles.items()},
                                               "action": action, "urls": list(urls)}) + b"\n")
            process.stdin.flush()
            count = 0
            provider = None
            while True:
                message = read_message(process, 240)
                if message.get("kind") == "ready":
                    timeout = message.get("timeout_seconds")
                    if provider is not None or type(timeout) is not int or not 1 <= timeout <= 600:
                        raise PipelineError("subscription-bridge-invalid-message")
                    provider = CodexSessionProvider(registration, timeout_seconds=timeout)
                    continue
                if message.get("kind") == "result":
                    process.wait(timeout=10)
                    return {**message["result"], "inference_requests": count}
                if provider is None or message.get("kind") != "inference" or message.get("sequence") != count + 1 or count >= 128:
                    raise PipelineError("subscription-bridge-invalid-message")
                count += 1
                try:
                    reply = provider.complete(inference_request(message, roles))
                    value = asdict(reply)
                    value["data"] = base64.b64encode(reply.data).decode("ascii")
                    response = {"sequence": count, "reply": value}
                except ReviewError as error:
                    response = {"sequence": count, "error": error.code.value, "diagnostic": error.diagnostic}
                process.stdin.write(canonical_json(response) + b"\n")
                process.stdin.flush()
                print(canonical_json({"stage": "model-baseline", "inference_requests": count}).decode(),
                      file=sys.stderr, flush=True)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            for stream in (process.stdin, process.stdout):
                stream.close()
