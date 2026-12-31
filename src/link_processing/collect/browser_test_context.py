"""Disposable QA context in connected Chrome; never touch normal-profile state."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import selectors
import subprocess
import time

from .adapters import AdapterError


def _read_status(process, timeout):
    selector=selectors.DefaultSelector()
    data=bytearray()
    deadline=time.monotonic()+timeout
    try:
        selector.register(process.stdout,selectors.EVENT_READ)
        while time.monotonic()<deadline:
            if not selector.select(max(0,deadline-time.monotonic())):break
            chunk=os.read(process.stdout.fileno(),1025-len(data))
            if not chunk:break
            data.extend(chunk)
            if len(data)>1024:break
            if b'\n' in data:
                value=json.loads(data.split(b'\n',1)[0])
                if isinstance(value,dict):return value
                break
    except (OSError,ValueError):
        pass
    finally:
        selector.close()
    raise AdapterError('browser-fresh-context-unavailable')


@contextmanager
def fresh_browser_target(endpoint):
    """Yield only our blank target ID, then dispose all temporary browser state."""
    helper=Path(__file__).with_suffix('.mjs')
    environment={k:v for k,v in os.environ.items() if k in {'PATH','HOME','LANG'}}
    try:
        process=subprocess.Popen(['node',str(helper)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,env=environment)
    except OSError:
        raise AdapterError('browser-fresh-context-unavailable') from None
    ready=False
    try:
        try:
            process.stdin.write(json.dumps({'endpoint':endpoint}).encode()+b'\n')
            process.stdin.flush()
        except OSError:
            raise AdapterError('browser-fresh-context-unavailable') from None
        value=_read_status(process,25)
        if (set(value)!={'status','target_id'} or value['status']!='created' or
                not isinstance(value['target_id'],str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,128}',value['target_id'])):
            raise AdapterError('browser-fresh-context-unavailable')
        ready=True
        yield value['target_id']
    finally:
        try:
            process.stdin.close()
            result=_read_status(process,12)
            process.wait(timeout=2)
            if ready and (result!={'status':'disposed'} or process.returncode!=0):
                raise AdapterError('browser-fresh-context-cleanup-failed')
        except (OSError,subprocess.TimeoutExpired,AdapterError):
            if ready:raise AdapterError('browser-fresh-context-cleanup-failed') from None
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stdout.close()
