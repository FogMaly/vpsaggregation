#!/usr/bin/env python3
"""Queue a recoverable heartbeat-only upgrade and its claim-bound attestation."""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import sys
from uuid import uuid4

from sqlalchemy import select

if __name__ == "__main__" and os.geteuid() != 0:
    print("legacy heartbeat upgrade requires effective UID 0", file=sys.stderr)
    raise SystemExit(77)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.api.routes.install import INSTALL_SCRIPT
from app.core.audit_context import (
    bind_audit_principal,
    initialize_audit_context,
    reset_audit_context,
)
from app.core.config import settings
from app.core.db import (
    async_session_factory,
    commit_with_mutation_audit,
    engine,
    prepare_database,
)
from app.core.enums import NodeStatus
from app.core.request_context import bind_request_id, reset_request_id
from app.models.remote_exec import RemoteExecTaskORM
from app.repositories.node_repo import NodeRepository
from app.repositories.remote_exec_repo import RemoteExecRepository
from scripts.onboard_managed_nodes_local_root import (
    LocalRunnerLock,
    require_local_root,
)


PROTOCOL = "legacy-heartbeat-upgrade/v3"
LEGACY_AGENT_VERSION = "bash-0.4"
REQUIRED_AGENT_VERSION = "bash-0.5"
LAUNCH_TASK_CREATOR = "system:local-root-heartbeat-upgrade:v3"
ATTEST_TASK_CREATOR = "system:local-root-heartbeat-attestation:v3"
LAUNCH_TASK_TIMEOUT_SECONDS = 120
ATTEST_TASK_TIMEOUT_SECONDS = 45
HEARTBEAT_VALIDATION_TIMEOUT_SECONDS = 50
NODE_ID_PATTERN = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
MAX_ATTEMPT = 9999
HEARTBEAT_MARKER = 'cat >"$HEARTBEAT_BIN" <<\'EOF\'\n'
HEARTBEAT_TERMINATOR = "\nEOF\n"
BOOTSTRAP_PATH = "/_vpsaggregation/bootstrap"
BOOTSTRAP_DIR = Path("/home/web/html/vpsaggregation-bootstrap")


def heartbeat_source() -> str:
    start = INSTALL_SCRIPT.index(HEARTBEAT_MARKER) + len(HEARTBEAT_MARKER)
    end = INSTALL_SCRIPT.index(HEARTBEAT_TERMINATOR, start)
    source = INSTALL_SCRIPT[start : end + 1]
    if source.count(f'agent_version="{REQUIRED_AGENT_VERSION}"') != 1:
        raise RuntimeError("installer heartbeat identity is invalid")
    if "timeout --signal=TERM --kill-after=5s" not in source:
        raise RuntimeError("installer heartbeat lacks the process-group timeout gate")
    forbidden = (
        "tailscale up",
        "tailscale down",
        "tailscale logout",
        "tailscale switch",
        "systemctl start tailscaled",
        "systemctl restart tailscaled",
        "systemctl enable tailscaled",
    )
    if any(value in source for value in forbidden):
        raise RuntimeError("installer heartbeat contains a Tailscale mutation")
    tailscale_lines = tuple(
        line.strip() for line in source.splitlines() if "tailscale" in line.lower()
    )
    if tailscale_lines != (
        "if command -v tailscale >/dev/null 2>&1; then",
        'runtime_overlay_ip="$(tailscale --socket="$OVERLAY_SOCKET" ip -4 2>/dev/null | head -n 1 || true)"',
        'runtime_overlay_ip="$(tailscale ip -4 2>/dev/null | head -n 1 || true)"',
        'metadata="$metadata,\\"capabilities\\":\\"overlay-network,tailscale\\""',
    ):
        raise RuntimeError("installer heartbeat Tailscale usage requires review")
    return source


HEARTBEAT_SOURCE = heartbeat_source()
HEARTBEAT_SHA256 = hashlib.sha256(HEARTBEAT_SOURCE.encode("utf-8")).hexdigest()


class _RawTemplate(str):
    pass


def _render(template: str, values: dict[str, object]) -> str:
    for name, value in values.items():
        replacement = str(value) if isinstance(value, _RawTemplate) else repr(value)
        template = template.replace(f"@@{name}@@", replacement)
    if re.search(r"@@[A-Z0-9_]+@@", template):
        raise RuntimeError("heartbeat runner template contains an unresolved value")
    return template


def runner_source() -> str:
    template = r'''#!/usr/bin/env python3
from __future__ import annotations
import argparse, base64, fcntl, hashlib, json, os, re, shutil, signal, stat, subprocess, sys, tempfile, time
from pathlib import Path
from urllib.parse import urlsplit

PROTOCOL = @@PROTOCOL@@
REQUIRED_AGENT_VERSION = @@REQUIRED_AGENT_VERSION@@
RUNNER_SPEC_SHA256 = @@RUNNER_SPEC_SHA256@@
HEARTBEAT = @@HEARTBEAT@@
HEARTBEAT_SHA256 = @@HEARTBEAT_SHA256@@
VALIDATION_TIMEOUT = @@VALIDATION_TIMEOUT@@
MAX_HEARTBEAT_SIZE = 131072
MAX_JOURNAL_SIZE = 524288
ENV = Path("/etc/vpsagg/node.env")
HEARTBEAT_PATH = Path("/usr/local/bin/vpsagg-heartbeat")
SERVICE = Path("/etc/systemd/system/vpsagg-node.service")
TIMER = Path("/etc/systemd/system/vpsagg-node.timer")
STATE = Path("/var/lib/vpsaggregation-heartbeat-upgrade")
TRANSACTION = STATE / "transaction-v3.json"
MARKER = STATE / "result-v3.json"
SERVICE_NAME = "vpsagg-node.service"
TIMER_NAME = "vpsagg-node.timer"

class RunnerError(RuntimeError): pass
class RunnerTerminated(RunnerError): pass

def digest(payload): return hashlib.sha256(payload).hexdigest()
def canonical(value): return (json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=True)+"\n").encode("ascii")

def secure_meta(path, mode, directory=False, size_limit=None):
    st=os.lstat(path); valid=stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode)
    if not valid or stat.S_ISLNK(st.st_mode) or st.st_uid or st.st_gid or stat.S_IMODE(st.st_mode)!=mode or (not directory and st.st_nlink!=1) or (size_limit is not None and st.st_size>size_limit):
        raise RunnerError("managed path metadata drifted: %s" % path)
    return st

def secure_parent(path, exact_mode=None):
    st=os.lstat(path)
    if not stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode) or st.st_uid or st.st_gid or stat.S_IMODE(st.st_mode)&0o022 or (exact_mode is not None and stat.S_IMODE(st.st_mode)!=exact_mode):
        raise RunnerError("managed parent metadata drifted: %s" % path)

def ensure_state():
    secure_parent(STATE.parent)
    if os.path.lexists(STATE): secure_meta(STATE,0o700,directory=True)
    else:
        os.mkdir(STATE,0o700); os.chown(STATE,0,0); sync_dir(STATE.parent); secure_meta(STATE,0o700,directory=True)

def sync_dir(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_CLOEXEC|os.O_NOFOLLOW)
    try: os.fsync(fd)
    finally: os.close(fd)

def atomic_bytes(path, payload, mode):
    fd,tmp=tempfile.mkstemp(prefix=".vpsagg-heartbeat-v3.",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as out:
            out.write(payload); out.flush(); os.fchmod(out.fileno(),mode); os.fchown(out.fileno(),0,0); os.fsync(out.fileno())
        os.replace(tmp,path); sync_dir(path.parent)
    finally:
        try: os.unlink(tmp)
        except FileNotFoundError: pass

def atomic_json(path, value): atomic_bytes(path,canonical(value),0o600)

def read_canonical_json(path, expected_fields):
    secure_meta(path,0o600,size_limit=MAX_JOURNAL_SIZE); raw=path.read_bytes()
    def unique(pairs):
        value={}
        for key,item in pairs:
            if key in value: raise RunnerError("duplicate journal field")
            value[key]=item
        return value
    try: value=json.loads(raw.decode("ascii"),object_pairs_hook=unique)
    except (UnicodeDecodeError,ValueError,TypeError) as exc: raise RunnerError("journal is invalid") from exc
    if not isinstance(value,dict) or set(value)!=set(expected_fields) or canonical(value)!=raw: raise RunnerError("journal schema drifted")
    return value

def parse_env(path, node):
    secure_meta(path,0o600,size_limit=65536); raw=path.read_text("utf-8")
    if not raw.endswith("\n"): raise RunnerError("node environment is not canonical")
    allowed={"CONTROL_PLANE_URL","NODE_TOKEN","NODE_API_KEY","NODE_ID","NODE_NAME","NODE_REGION","NODE_IP","NODE_PLATFORM","OVERLAY_LOGIN_SERVER","OVERLAY_IP","OVERLAY_SOCKET","OVERLAY_NETNS","SITE_ID","ADVERTISE_ROUTES","REMOTE_EXEC_RESULT_DIR"}
    required={"CONTROL_PLANE_URL","NODE_TOKEN","NODE_API_KEY","NODE_ID","NODE_NAME","NODE_REGION","NODE_IP","NODE_PLATFORM"}
    safe=frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_@%+=:,./-#~")
    def decode(word):
        if word=="''": return ""
        if not word: raise RunnerError("node environment value is invalid")
        output=[]; index=0
        while index<len(word):
            character=word[index]
            if character=="\\":
                index+=1
                if index>=len(word) or word[index] in "\r\n\x00": raise RunnerError("node environment escape is invalid")
                output.append(word[index])
            elif character in safe or character.isalnum(): output.append(character)
            else: raise RunnerError("node environment shell syntax is invalid")
            index+=1
        return "".join(output)
    values={}
    for line in raw[:-1].split("\n"):
        if not line or "=" not in line: raise RunnerError("node environment assignment is invalid")
        key,word=line.split("=",1)
        if key not in allowed or key in values: raise RunnerError("node environment key is invalid")
        values[key]=decode(word)
    if not required.issubset(values): raise RunnerError("node environment schema is incomplete")
    values.setdefault("REMOTE_EXEC_RESULT_DIR","/etc/vpsagg/remote-exec-results")
    token=values.get("NODE_TOKEN",""); url=values.get("CONTROL_PLANE_URL","")
    if values.get("NODE_ID")!=node or not 16<=len(token)<=4096 or values.get("NODE_API_KEY")!=token or values.get("NODE_PLATFORM")!="linux" or values.get("REMOTE_EXEC_RESULT_DIR")!="/etc/vpsagg/remote-exec-results" or values.get("OVERLAY_SOCKET","") not in {"","/run/vpsaggregation-overlay/tailscaled.sock"}: raise RunnerError("node credential identity drifted")
    parsed=urlsplit(url)
    try: port=parsed.port
    except ValueError as exc: raise RunnerError("control-plane URL is invalid") from exc
    if parsed.scheme!="https" or not parsed.hostname or parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment or parsed.path not in {"/api","/api/"} or (port is not None and not 1<=port<=65535):
        raise RunnerError("control-plane URL is invalid")
    return values

def parse_unit(payload):
    if len(payload)>65536 or b"\x00" in payload: raise RunnerError("unit file is invalid")
    try: lines=payload.decode("utf-8").splitlines()
    except UnicodeDecodeError as exc: raise RunnerError("unit encoding is invalid") from exc
    sections=[]; current=None; values={}
    for line in lines:
        if not line: continue
        if line!=line.strip() or line.startswith(("#",";")): raise RunnerError("unit formatting drifted")
        if line.startswith("[") and line.endswith("]"):
            current=line[1:-1]
            if not current or current in values: raise RunnerError("unit section drifted")
            sections.append(current); values[current]={}; continue
        if current is None or "=" not in line: raise RunnerError("unit directive is invalid")
        key,value=line.split("=",1)
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*",key) or key in values[current]: raise RunnerError("unit directive drifted")
        values[current][key]=value
    return sections,values

def target_service(payload):
    sections,values=parse_unit(payload)
    if sections!=["Unit","Service"] or values["Unit"]!={"Description":"VPSAggregation node heartbeat","Wants":"network-online.target","After":"network-online.target"}:
        raise RunnerError("heartbeat unit identity drifted")
    service=values["Service"]
    required={"Type":"oneshot","Environment":"VPSAGG_ENV_FILE=/etc/vpsagg/node.env","ExecStart":"/usr/local/bin/vpsagg-heartbeat"}
    bounds={"TimeoutStartSec":"420s","TimeoutStopSec":"15s","KillMode":"control-group"}
    if any(service.get(key)!=value for key,value in required.items()) or set(service)-set(required)-set(bounds): raise RunnerError("heartbeat service schema drifted")
    return ("[Unit]\nDescription=VPSAggregation node heartbeat\nWants=network-online.target\nAfter=network-online.target\n\n[Service]\nType=oneshot\nEnvironment=VPSAGG_ENV_FILE=/etc/vpsagg/node.env\nExecStart=/usr/local/bin/vpsagg-heartbeat\nTimeoutStartSec=420s\nTimeoutStopSec=15s\nKillMode=control-group\n").encode("ascii")

def validate_timer(payload):
    sections,values=parse_unit(payload)
    expected_unit={"Description":"Run VPSAggregation node heartbeat periodically"}
    expected_install={"WantedBy":"timers.target"}
    timer=values.get("Timer",{})
    interval=timer.get("OnUnitActiveSec","")
    if sections!=["Unit","Timer","Install"] or values.get("Unit")!=expected_unit or values.get("Install")!=expected_install or set(timer)!={"OnBootSec","OnUnitActiveSec","Unit"} or timer.get("OnBootSec")!="15s" or timer.get("Unit")!=SERVICE_NAME or not re.fullmatch(r"[1-9][0-9]{0,3}s",interval) or not 5<=int(interval[:-1])<=3600:
        raise RunnerError("heartbeat timer identity drifted")

def trusted_executable(name):
    value=shutil.which(name)
    if not value: raise RunnerError("required executable is unavailable: %s" % name)
    value=os.path.realpath(value); st=os.lstat(value)
    if not os.path.isabs(value) or not stat.S_ISREG(st.st_mode) or st.st_uid or st.st_gid or stat.S_IMODE(st.st_mode)&0o022 or not os.access(value,os.X_OK): raise RunnerError("required executable identity is unsafe: %s" % name)
    return value

def run_systemctl(*arguments, check=True):
    result=subprocess.run([trusted_executable("systemctl"),*arguments],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=4,check=False)
    if check and result.returncode: raise RunnerError("systemd operation failed: %s" % arguments[0])
    return result.returncode

def systemctl_properties(unit, names):
    command=[trusted_executable("systemctl"),"show","--no-pager",*["--property="+name for name in names],unit]
    result=subprocess.run(command,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=4,check=False)
    if result.returncode or len(result.stdout)>16384: raise RunnerError("systemd effective-unit query failed")
    try: lines=result.stdout.decode("utf-8").splitlines()
    except UnicodeDecodeError as exc: raise RunnerError("systemd effective-unit output is invalid") from exc
    values={}
    for line in lines:
        if "=" not in line: raise RunnerError("systemd effective-unit output is invalid")
        key,value=line.split("=",1)
        if key not in names or key in values: raise RunnerError("systemd effective-unit property drifted")
        values[key]=value
    if set(values)!=set(names): raise RunnerError("systemd effective-unit property is missing")
    return values

def validate_effective_units():
    service=systemctl_properties(SERVICE_NAME,("FragmentPath","DropInPaths","Type","Environment","ExecStart","KillMode"))
    timer=systemctl_properties(TIMER_NAME,("FragmentPath","DropInPaths","Unit","UnitFileState"))
    heartbeat=str(HEARTBEAT_PATH)
    if service["FragmentPath"]!=str(SERVICE) or service["DropInPaths"] or service["Type"]!="oneshot" or service["Environment"]!="VPSAGG_ENV_FILE=/etc/vpsagg/node.env" or service["KillMode"]!="control-group" or not service["ExecStart"].startswith("{ path="+heartbeat+" ; argv[]="+heartbeat+" ; ") or service["ExecStart"].count(heartbeat)!=2:
        raise RunnerError("effective heartbeat service identity drifted")
    if timer!={"FragmentPath":str(TIMER),"DropInPaths":"","Unit":SERVICE_NAME,"UnitFileState":"enabled"}:
        raise RunnerError("effective heartbeat timer identity drifted")

TX_FIELDS=("attest_task_id","format","heartbeat_after_sha256","heartbeat_before_b64","heartbeat_before_sha256","launch_task_id","node_id","runner_spec_sha256","service_after_sha256","service_before_b64","service_before_sha256")
MARKER_FIELDS=("agent_version","attest_task_id","format","heartbeat_sha256","launch_task_id","node_id","outcome","runner_spec_sha256","service_sha256","tailscale_mutated","timer_sha256")

def transaction_value(node,launch_task,attest_task,old_heartbeat,old_service,new_service):
    return {"attest_task_id":attest_task,"format":PROTOCOL,"heartbeat_after_sha256":HEARTBEAT_SHA256,"heartbeat_before_b64":base64.b64encode(old_heartbeat).decode("ascii"),"heartbeat_before_sha256":digest(old_heartbeat),"launch_task_id":launch_task,"node_id":node,"runner_spec_sha256":RUNNER_SPEC_SHA256,"service_after_sha256":digest(new_service),"service_before_b64":base64.b64encode(old_service).decode("ascii"),"service_before_sha256":digest(old_service)}

def marker_value(node,launch_task,attest_task,service_payload,timer_payload):
    return {"agent_version":REQUIRED_AGENT_VERSION,"attest_task_id":attest_task,"format":PROTOCOL,"heartbeat_sha256":HEARTBEAT_SHA256,"launch_task_id":launch_task,"node_id":node,"outcome":"committed","runner_spec_sha256":RUNNER_SPEC_SHA256,"service_sha256":digest(service_payload),"tailscale_mutated":False,"timer_sha256":digest(timer_payload)}

def unlink_synced(path):
    try: os.unlink(path); sync_dir(path.parent)
    except FileNotFoundError: pass

def restore_transaction():
    if not os.path.lexists(TRANSACTION): return True
    tx=read_canonical_json(TRANSACTION,TX_FIELDS)
    try:
        old_heartbeat=base64.b64decode(tx["heartbeat_before_b64"],validate=True); old_service=base64.b64decode(tx["service_before_b64"],validate=True)
    except (ValueError,TypeError) as exc: raise RunnerError("transaction backup is invalid") from exc
    if digest(old_heartbeat)!=tx["heartbeat_before_sha256"] or digest(old_service)!=tx["service_before_sha256"] or tx["format"]!=PROTOCOL or tx["runner_spec_sha256"]!=RUNNER_SPEC_SHA256: raise RunnerError("transaction identity drifted")
    current_heartbeat=HEARTBEAT_PATH.read_bytes(); current_service=SERVICE.read_bytes()
    if digest(current_heartbeat) not in {tx["heartbeat_before_sha256"],tx["heartbeat_after_sha256"]} or digest(current_service) not in {tx["service_before_sha256"],tx["service_after_sha256"]}: raise RunnerError("transaction target drifted")
    try:
        atomic_bytes(HEARTBEAT_PATH,old_heartbeat,0o755); atomic_bytes(SERVICE,old_service,0o644); run_systemctl("daemon-reload")
    except Exception: return False
    unlink_synced(TRANSACTION); unlink_synced(MARKER); return True

def validation_wrapper(node):
    real=trusted_executable("curl")
    directory=Path(tempfile.mkdtemp(prefix="validation-",dir=STATE)); os.chmod(directory,0o700); os.chown(directory,0,0)
    wrapper=directory/"curl"
    payload=b"""#!/usr/bin/env python3\nimport os,sys\nsuffix=\"/nodes/\"+os.environ[\"VPSAGG_VALIDATION_NODE_ID\"]+\"/exec/claim\"\nif any(value.split(\"?\",1)[0].endswith(suffix) for value in sys.argv[1:] if value.startswith((\"https://\",\"http://\"))):\n sys.stdout.write(\"{}\")\n raise SystemExit(0)\nreal=os.environ[\"VPSAGG_REAL_CURL\"]\nos.execv(real,[real,*sys.argv[1:]])\n"""
    atomic_bytes(wrapper,payload,0o755)
    return directory,real

def validate_new_heartbeat(node):
    directory,real=validation_wrapper(node)
    environment=os.environ.copy(); environment["PATH"]=str(directory)+os.pathsep+environment.get("PATH","")
    environment["VPSAGG_ENV_FILE"]=str(ENV); environment["VPSAGG_REAL_CURL"]=real; environment["VPSAGG_VALIDATION_NODE_ID"]=node
    process=None
    def terminate_group():
        if process is None: return
        try: os.killpg(process.pid,signal.SIGTERM)
        except ProcessLookupError: return
        try: process.wait(timeout=2)
        except subprocess.TimeoutExpired: pass
        time.sleep(0.1)
        try: os.killpg(process.pid,signal.SIGKILL)
        except ProcessLookupError: pass
        try: process.wait(timeout=2)
        except subprocess.TimeoutExpired: pass
    try:
        process=subprocess.Popen([str(HEARTBEAT_PATH)],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,env=environment,start_new_session=True)
        try: returncode=process.wait(timeout=VALIDATION_TIMEOUT)
        except subprocess.TimeoutExpired as exc:
            terminate_group(); raise RunnerError("new heartbeat validation timed out") from exc
        if returncode: raise RunnerError("new heartbeat validation failed")
    except BaseException:
        terminate_group(); raise
    finally:
        terminate_group(); shutil.rmtree(directory,ignore_errors=True)

def preflight(node):
    if os.geteuid() or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}",node): raise RunnerError("invalid runner identity")
    secure_parent(ENV.parent,0o700); secure_parent(HEARTBEAT_PATH.parent); secure_parent(SERVICE.parent)
    secure_meta(ENV,0o600,size_limit=65536); secure_meta(HEARTBEAT_PATH,0o755,size_limit=MAX_HEARTBEAT_SIZE); secure_meta(SERVICE,0o644,size_limit=65536); secure_meta(TIMER,0o644,size_limit=65536)
    parse_env(ENV,node); target_service(SERVICE.read_bytes()); validate_timer(TIMER.read_bytes())
    if run_systemctl("is-active","--quiet",TIMER_NAME,check=False) or run_systemctl("is-enabled","--quiet",TIMER_NAME,check=False): raise RunnerError("heartbeat timer is not active and enabled")
    validate_effective_units()

def launch(node,launch_task,attest_task):
    preflight(node); ensure_state()
    lock_fd=os.open(STATE,os.O_RDONLY|os.O_DIRECTORY|os.O_CLOEXEC|os.O_NOFOLLOW)
    try: fcntl.flock(lock_fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError as exc: os.close(lock_fd); raise RunnerError("heartbeat upgrade is already running") from exc
    try:
        if not restore_transaction(): raise RunnerError("an earlier heartbeat rollback is incomplete")
        old_heartbeat=HEARTBEAT_PATH.read_bytes(); old_service=SERVICE.read_bytes(); timer_payload=TIMER.read_bytes(); new_service=target_service(old_service)
        if digest(HEARTBEAT)!=HEARTBEAT_SHA256: raise RunnerError("embedded heartbeat identity drifted")
        syntax=subprocess.run(["/bin/bash","-n"],input=HEARTBEAT,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=5,check=False)
        if syntax.returncode: raise RunnerError("embedded heartbeat syntax is invalid")
        tx=transaction_value(node,launch_task,attest_task,old_heartbeat,old_service,new_service); atomic_json(TRANSACTION,tx)
        try:
            atomic_bytes(HEARTBEAT_PATH,HEARTBEAT,0o755); atomic_bytes(SERVICE,new_service,0o644); run_systemctl("daemon-reload"); validate_effective_units()
            if HEARTBEAT_PATH.read_bytes()!=HEARTBEAT or SERVICE.read_bytes()!=new_service: raise RunnerError("activated heartbeat files drifted")
            validate_new_heartbeat(node)
            atomic_json(MARKER,marker_value(node,launch_task,attest_task,new_service,timer_payload)); unlink_synced(TRANSACTION)
        except BaseException:
            if not restore_transaction(): raise RunnerError("heartbeat rollback is incomplete")
            raise
        print(canonical({"accepted":True,"agent_version":REQUIRED_AGENT_VERSION,"attest_task_id":attest_task,"heartbeat_sha256":HEARTBEAT_SHA256,"launch_task_id":launch_task,"node_id":node,"tailscale_mutated":False}).decode("ascii"),end="")
    finally:
        fcntl.flock(lock_fd,fcntl.LOCK_UN); os.close(lock_fd)

def attest(node,launch_task,attest_task):
    preflight(node); secure_meta(STATE,0o700,directory=True)
    if os.path.lexists(TRANSACTION): raise RunnerError("heartbeat transaction is incomplete")
    marker=read_canonical_json(MARKER,MARKER_FIELDS); service_payload=SERVICE.read_bytes(); timer_payload=TIMER.read_bytes(); target_service(service_payload)
    expected=marker_value(node,launch_task,attest_task,service_payload,timer_payload)
    if marker!=expected or HEARTBEAT_PATH.read_bytes()!=HEARTBEAT: raise RunnerError("heartbeat attestation failed")
    print(canonical({**expected,"attested":True}).decode("ascii"),end="")

def terminated(_signum,_frame): raise RunnerTerminated("heartbeat runner was terminated")

def main():
    parser=argparse.ArgumentParser(); mode=parser.add_mutually_exclusive_group(required=True); mode.add_argument("--launch",action="store_true"); mode.add_argument("--attest",action="store_true")
    parser.add_argument("--node-id",required=True); parser.add_argument("--launch-task-id",required=True); parser.add_argument("--attest-task-id",required=True); args=parser.parse_args()
    for value in (args.launch_task_id,args.attest_task_id):
        if not re.fullmatch(r"rex_[0-9a-f]{16}",value): raise RunnerError("task identity is invalid")
    signal.signal(signal.SIGTERM,terminated); signal.signal(signal.SIGINT,terminated)
    if args.launch: launch(args.node_id,args.launch_task_id,args.attest_task_id)
    else: attest(args.node_id,args.launch_task_id,args.attest_task_id)

if __name__=="__main__": main()
'''
    # The runner hash is inserted through a fixed-point-independent spec hash:
    # it binds every functional byte while replacing only its own display value.
    values = {
        "PROTOCOL": PROTOCOL,
        "REQUIRED_AGENT_VERSION": REQUIRED_AGENT_VERSION,
        "RUNNER_SPEC_SHA256": "@RUNNER_SPEC_SHA256@",
        "HEARTBEAT": HEARTBEAT_SOURCE.encode("utf-8"),
        "HEARTBEAT_SHA256": HEARTBEAT_SHA256,
        "VALIDATION_TIMEOUT": HEARTBEAT_VALIDATION_TIMEOUT_SECONDS,
    }
    rendered = _render(template, values)
    spec_sha256 = hashlib.sha256(rendered.encode("utf-8")).hexdigest()
    return rendered.replace("@RUNNER_SPEC_SHA256@", spec_sha256)


RUNNER_SOURCE = runner_source()
RUNNER_SHA256 = hashlib.sha256(RUNNER_SOURCE.encode("utf-8")).hexdigest()
RUNNER_NAME = f"legacy-heartbeat-upgrade-v3-{RUNNER_SHA256}.py"


def _validate_runner_identity() -> str:
    match = re.search(
        r"^RUNNER_SPEC_SHA256 = ['\"]([0-9a-f]{64})['\"]$",
        RUNNER_SOURCE,
        re.MULTILINE,
    )
    if match is None:
        raise RuntimeError("heartbeat runner spec identity is absent")
    normalized = RUNNER_SOURCE.replace(match.group(1), "@RUNNER_SPEC_SHA256@", 1)
    if hashlib.sha256(normalized.encode("utf-8")).hexdigest() != match.group(1):
        raise RuntimeError("heartbeat runner spec identity drifted")
    return match.group(1)


RUNNER_SPEC_SHA256 = _validate_runner_identity()


def _recover_interrupted_runner_publication(
    directory: int,
    existing: int,
    info: os.stat_result,
) -> os.stat_result:
    if info.st_nlink == 1:
        return info
    if info.st_nlink != 2:
        raise RuntimeError("staged heartbeat runner link count drifted")
    pattern = re.compile(
        rf"^\.{re.escape(RUNNER_NAME)}\.[0-9a-f]{{32}}\.tmp$"
    )
    candidates: list[str] = []
    for name in os.listdir(directory):
        if pattern.fullmatch(name) is None:
            continue
        try:
            candidate = os.stat(name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            continue
        if (
            stat.S_ISREG(candidate.st_mode)
            and candidate.st_dev == info.st_dev
            and candidate.st_ino == info.st_ino
        ):
            candidates.append(name)
    if len(candidates) != 1:
        raise RuntimeError("staged heartbeat runner publication is ambiguous")
    os.unlink(candidates[0], dir_fd=directory)
    os.fsync(directory)
    recovered = os.fstat(existing)
    if (
        recovered.st_dev != info.st_dev
        or recovered.st_ino != info.st_ino
        or recovered.st_nlink != 1
    ):
        raise RuntimeError("staged heartbeat runner publication recovery failed")
    return recovered


def task_id_for_node(node_id: str, phase: str = "launch", attempt: int = 1) -> str:
    if NODE_ID_PATTERN.fullmatch(node_id) is None:
        raise ValueError("node identity is invalid")
    if phase not in {"launch", "attest"}:
        raise ValueError("heartbeat upgrade phase is invalid")
    if not 1 <= attempt <= MAX_ATTEMPT:
        raise ValueError("heartbeat upgrade attempt is invalid")
    digest = hashlib.sha256(
        f"{PROTOCOL}\0{RUNNER_SHA256}\0{node_id}\0{phase}\0{attempt}".encode()
    ).hexdigest()
    return f"rex_{digest[:16]}"


def _launcher_env_parser(node_id: str) -> str:
    return f'''import os,stat,sys
from urllib.parse import urlsplit
p=sys.argv[1]; node=sys.argv[2]; d=os.lstat(os.path.dirname(p)); s=os.lstat(p)
if not stat.S_ISDIR(d.st_mode) or stat.S_ISLNK(d.st_mode) or d.st_uid or d.st_gid or stat.S_IMODE(d.st_mode)!=0o700 or not stat.S_ISREG(s.st_mode) or stat.S_ISLNK(s.st_mode) or s.st_uid or s.st_gid or stat.S_IMODE(s.st_mode)!=0o600 or s.st_nlink!=1 or s.st_size>65536: raise SystemExit(73)
raw=open(p,encoding="utf-8").read()
if not raw.endswith("\\n"): raise SystemExit(73)
a={{"CONTROL_PLANE_URL","NODE_TOKEN","NODE_API_KEY","NODE_ID","NODE_NAME","NODE_REGION","NODE_IP","NODE_PLATFORM","OVERLAY_LOGIN_SERVER","OVERLAY_IP","OVERLAY_SOCKET","OVERLAY_NETNS","SITE_ID","ADVERTISE_ROUTES","REMOTE_EXEC_RESULT_DIR"}}
r={{"CONTROL_PLANE_URL","NODE_TOKEN","NODE_API_KEY","NODE_ID","NODE_NAME","NODE_REGION","NODE_IP","NODE_PLATFORM"}}
safe=frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_@%+=:,./-#~")
def dec(w):
 if w=="''": return ""
 if not w: raise SystemExit(73)
 out=[]; i=0
 while i<len(w):
  c=w[i]
  if c=="\\\\":
   i+=1
   if i>=len(w) or w[i] in "\\r\\n\\x00": raise SystemExit(73)
   out.append(w[i])
  elif c in safe or c.isalnum(): out.append(c)
  else: raise SystemExit(73)
  i+=1
 return "".join(out)
v={{}}
for line in raw[:-1].split("\\n"):
 if not line or "=" not in line: raise SystemExit(73)
 k,w=line.split("=",1)
 if k not in a or k in v: raise SystemExit(73)
 v[k]=dec(w)
if not r.issubset(v): raise SystemExit(73)
v.setdefault("REMOTE_EXEC_RESULT_DIR","/etc/vpsagg/remote-exec-results")
u=urlsplit(v.get("CONTROL_PLANE_URL",""))
try: port=u.port
except ValueError: raise SystemExit(73)
token=v.get("NODE_TOKEN","")
if v.get("NODE_ID")!=node or not 16<=len(token)<=4096 or v.get("NODE_API_KEY")!=token or v.get("NODE_PLATFORM")!="linux" or v.get("REMOTE_EXEC_RESULT_DIR")!="/etc/vpsagg/remote-exec-results" or v.get("OVERLAY_SOCKET","") not in {{"","/run/vpsaggregation-overlay/tailscaled.sock"}} or u.scheme!="https" or not u.hostname or u.username is not None or u.password is not None or u.query or u.fragment or u.path not in {{"/api","/api/"}} or (port is not None and not 1<=port<=65535): raise SystemExit(73)
print(u.scheme+"://"+u.netloc)
'''


def upgrade_command(node_id: str, phase: str = "launch", attempt: int = 1) -> str:
    launch_task_id = task_id_for_node(node_id, "launch", attempt)
    attest_task_id = task_id_for_node(node_id, "attest", attempt)
    task_id_for_node(node_id, phase, attempt)
    parser = _launcher_env_parser(node_id)
    mode = "--launch" if phase == "launch" else "--attest"
    command = f'''set -eu
umask 077
e=/etc/vpsagg/node.env
o=$(python3 -I -c {shlex.quote(parser)} "$e" {shlex.quote(node_id)})
unset NODE_TOKEN NODE_API_KEY VPSAGG_NODE_TOKEN VPSAGG_API_KEY
t=$(mktemp)
trap 'rm -f "$t"' EXIT
curl -fsS --proto '=https' --tlsv1.2 --connect-timeout 4 --max-time 12 "$o{BOOTSTRAP_PATH}/{RUNNER_NAME}" >"$t"
[ "$(sha256sum "$t" | cut -d' ' -f1)" = {RUNNER_SHA256} ]
chmod 0700 "$t"; chown root:root "$t"
python3 -I "$t" {mode} --node-id {shlex.quote(node_id)} --launch-task-id {launch_task_id} --attest-task-id {attest_task_id}
'''
    if len(command.encode("utf-8")) > 4000:
        raise RuntimeError("heartbeat upgrade launcher exceeds the remote command bound")
    return command


def stage_runner() -> None:
    payload = RUNNER_SOURCE.encode("utf-8")
    directory = os.open(
        BOOTSTRAP_DIR,
        os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW,
    )
    try:
        metadata = os.fstat(directory)
        if metadata.st_uid or metadata.st_gid or stat.S_IMODE(metadata.st_mode) != 0o755:
            raise RuntimeError("bootstrap directory is not authoritative")
        try:
            existing = os.open(
                RUNNER_NAME,
                os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC,
                dir_fd=directory,
            )
        except FileNotFoundError:
            existing = None
        if existing is not None:
            try:
                info = os.fstat(existing)
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_size != len(payload)
                    or info.st_uid
                    or info.st_gid
                    or stat.S_IMODE(info.st_mode) != 0o644
                ):
                    raise RuntimeError("staged heartbeat runner type drifted")
                value = b""
                while len(value) <= len(payload):
                    chunk = os.read(existing, min(65536, len(payload) + 1 - len(value)))
                    if not chunk:
                        break
                    value += chunk
                if value != payload:
                    raise RuntimeError("staged heartbeat runner drifted")
                _recover_interrupted_runner_publication(directory, existing, info)
                return
            finally:
                os.close(existing)
        temporary = f".{RUNNER_NAME}.{uuid4().hex}.tmp"
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
            dir_fd=directory,
        )
        try:
            with os.fdopen(descriptor, "wb", closefd=True) as handle:
                handle.write(payload)
                handle.flush()
                os.fchmod(handle.fileno(), 0o644)
                os.fchown(handle.fileno(), 0, 0)
                os.fsync(handle.fileno())
        except BaseException:
            try:
                os.close(descriptor)
            except OSError:
                pass
            raise
        try:
            os.link(
                temporary,
                RUNNER_NAME,
                src_dir_fd=directory,
                dst_dir_fd=directory,
                follow_symlinks=False,
            )
            os.unlink(temporary, dir_fd=directory)
            os.fsync(directory)
        finally:
            try:
                os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass
    finally:
        os.close(directory)


def _task_matches(
    task: RemoteExecTaskORM,
    node_id: str,
    phase: str,
    attempt: int,
) -> bool:
    creator = LAUNCH_TASK_CREATOR if phase == "launch" else ATTEST_TASK_CREATOR
    timeout = (
        LAUNCH_TASK_TIMEOUT_SECONDS if phase == "launch" else ATTEST_TASK_TIMEOUT_SECONDS
    )
    return bool(
        task.task_id == task_id_for_node(node_id, phase, attempt)
        and task.node_id == node_id
        and task.command == upgrade_command(node_id, phase, attempt)
        and task.timeout_seconds == timeout
        and task.created_by == creator
        and task.managed_enrollment_id is None
    )


def attestation_output(node_id: str, attempt: int) -> str:
    launch_id = task_id_for_node(node_id, "launch", attempt)
    attest_id = task_id_for_node(node_id, "attest", attempt)
    # The service and timer hashes are node-specific and are checked inside the
    # canonical marker. The fixed prefix remains enough to reject unrelated output.
    return (
        f'{{"agent_version":"{REQUIRED_AGENT_VERSION}","attest_task_id":"{attest_id}",'
        f'"attested":true,"format":"{PROTOCOL}","heartbeat_sha256":"{HEARTBEAT_SHA256}",'
        f'"launch_task_id":"{launch_id}","node_id":"{node_id}","outcome":"committed",'
        f'"runner_spec_sha256":"'
    )


def _parse_attestation_output(
    payload: str,
    node_id: str,
    attempt: int,
) -> dict[str, object] | None:
    if not 1 <= len(payload.encode("utf-8")) <= 8192:
        return None

    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        value: dict[str, object] = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("duplicate attestation field")
            value[key] = item
        return value

    try:
        value = json.loads(payload, object_pairs_hook=unique)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(value, dict) or (
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        + "\n"
        != payload
    ):
        return None
    launch_id = task_id_for_node(node_id, "launch", attempt)
    attest_id = task_id_for_node(node_id, "attest", attempt)
    fixed: dict[str, object] = {
        "agent_version": REQUIRED_AGENT_VERSION,
        "attest_task_id": attest_id,
        "attested": True,
        "format": PROTOCOL,
        "heartbeat_sha256": HEARTBEAT_SHA256,
        "launch_task_id": launch_id,
        "node_id": node_id,
        "outcome": "committed",
        "runner_spec_sha256": RUNNER_SPEC_SHA256,
        "tailscale_mutated": False,
    }
    digest_fields = {"service_sha256", "timer_sha256"}
    if set(value) != set(fixed) | digest_fields:
        return None
    if any(value.get(key) != expected for key, expected in fixed.items()):
        return None
    if any(
        not isinstance(value.get(key), str)
        or re.fullmatch(r"[0-9a-f]{64}", str(value[key])) is None
        for key in digest_fields
    ):
        return None
    return value


def _result_digest(task: RemoteExecTaskORM) -> str:
    values = {
        "error": task.error,
        "exit_code": task.exit_code,
        "stderr": task.stderr,
        "stdout": task.stdout,
    }
    return hashlib.sha256(
        json.dumps(
            values,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _attestation_succeeded(
    task: RemoteExecTaskORM,
    node_id: str,
    attempt: int,
) -> bool:
    stdout = task.stdout or ""
    return bool(
        _task_matches(task, node_id, "attest", attempt)
        and task.status == "finished"
        and task.exit_code == 0
        and task.error is None
        and task.stderr in {None, ""}
        and _parse_attestation_output(stdout, node_id, attempt) is not None
        and task.result_digest == _result_digest(task)
        and isinstance(task.claim_token_hash, str)
        and re.fullmatch(r"[0-9a-f]{64}", task.claim_token_hash)
        and task.started_at is not None
        and task.finished_at is not None
        and task.created_at <= task.started_at <= task.finished_at
        and task.claim_expires_at is not None
        and task.claim_expires_at > task.finished_at
    )


async def queue(node_id: str, attempt: int) -> dict[str, object]:
    async with async_session_factory() as session:
        repository = RemoteExecRepository(session)
        await repository.lock_managed_onboarding_gate()
        node = await NodeRepository(session).get_by_node_id_for_update(node_id)
        now = datetime.utcnow()
        status = str(
            getattr(
                getattr(node, "status", None),
                "value",
                getattr(node, "status", ""),
            )
        )
        if not (
            node is not None
            and status
            in {
                NodeStatus.ENABLED.value,
                NodeStatus.HEALTHY.value,
                NodeStatus.DEGRADED.value,
            }
            and settings.remote_exec.enabled
            and node.remote_exec_enabled
            and node.auto_update_enabled
            and node.access_token_hash
            and node.access_token_revoked_at is None
            and node.last_heartbeat_at is not None
            and node.last_heartbeat_at
            > now - timedelta(seconds=settings.heartbeat.timeout_seconds)
            and node.agent_version in {LEGACY_AGENT_VERSION, REQUIRED_AGENT_VERSION}
        ):
            raise RuntimeError("node is not eligible for a heartbeat-only upgrade")

        launch_id = task_id_for_node(node_id, "launch", attempt)
        attest_id = task_id_for_node(node_id, "attest", attempt)
        result = await session.execute(
            select(RemoteExecTaskORM)
            .where(RemoteExecTaskORM.task_id.in_((launch_id, attest_id)))
            .order_by(RemoteExecTaskORM.created_at.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        existing = {task.task_id: task for task in result.scalars().all()}
        if existing:
            if launch_id not in existing or set(existing) - {launch_id, attest_id}:
                raise RuntimeError("heartbeat upgrade task sequence is incomplete")
            launch = existing[launch_id]
            attest = existing.get(attest_id)
            if not _task_matches(launch, node_id, "launch", attempt) or (
                attest is not None
                and not _task_matches(attest, node_id, "attest", attempt)
            ):
                raise RuntimeError("heartbeat upgrade task identity drifted")
            if attest is None:
                if (
                    launch.status != "finished"
                    or node.agent_version != REQUIRED_AGENT_VERSION
                    or launch.finished_at is None
                    or node.last_heartbeat_at < launch.finished_at
                ):
                    return {
                        "attempt": attempt,
                        "attest_status": "not-queued",
                        "attest_task_id": attest_id,
                        "attested": False,
                        "launch_status": launch.status,
                        "launch_task_id": launch_id,
                        "phase": "waiting-for-launch-terminal",
                    }
                other = await session.scalar(
                    select(RemoteExecTaskORM.task_id)
                    .where(
                        RemoteExecTaskORM.node_id == node_id,
                        RemoteExecTaskORM.task_id != launch_id,
                        RemoteExecTaskORM.status.in_(("queued", "running")),
                    )
                    .limit(1)
                )
                if other is not None:
                    raise RuntimeError("node already has queued or running remote work")
                attest = RemoteExecTaskORM(
                    task_id=attest_id,
                    node_id=node_id,
                    command=upgrade_command(node_id, "attest", attempt),
                    status="queued",
                    timeout_seconds=ATTEST_TASK_TIMEOUT_SECONDS,
                    created_by=ATTEST_TASK_CREATOR,
                    managed_enrollment_id=None,
                    created_at=now,
                    updated_at=now,
                )
                session.add(attest)
                await session.flush()
                await commit_with_mutation_audit(session)
            return {
                "attempt": attempt,
                "attest_status": attest.status,
                "attest_task_id": attest_id,
                "attested": _attestation_succeeded(attest, node_id, attempt),
                "launch_status": launch.status,
                "launch_task_id": launch_id,
                "phase": "attest",
            }

        other = await session.scalar(
            select(RemoteExecTaskORM.task_id)
            .where(
                RemoteExecTaskORM.node_id == node_id,
                RemoteExecTaskORM.status.in_(("queued", "running")),
            )
            .limit(1)
        )
        if other is not None:
            raise RuntimeError("node already has queued or running remote work")

        # bash-0.4 cannot return the one-time result claim. Queue only the
        # installer now; a later invocation adds attestation after this row is
        # terminal and bash-0.5 is visible, preventing a concurrent heartbeat
        # from claiming proof while installation is still in flight.
        launch = RemoteExecTaskORM(
            task_id=launch_id,
            node_id=node_id,
            command=upgrade_command(node_id, "launch", attempt),
            status="queued",
            timeout_seconds=LAUNCH_TASK_TIMEOUT_SECONDS,
            created_by=LAUNCH_TASK_CREATOR,
            managed_enrollment_id=None,
            created_at=now,
            updated_at=now,
        )
        session.add(launch)
        await session.flush()
        await commit_with_mutation_audit(session)
        return {
            "attempt": attempt,
            "attest_status": "not-queued",
            "attest_task_id": attest_id,
            "attested": False,
            "launch_status": launch.status,
            "launch_task_id": launch.task_id,
            "phase": "launch",
        }


async def run() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--node-id", required=True)
    parser.add_argument("--attempt", type=int, default=1)
    parser.add_argument("--execute", action="store_true", required=True)
    args = parser.parse_args()
    if NODE_ID_PATTERN.fullmatch(args.node_id) is None:
        parser.error("--node-id is invalid")
    if not 1 <= args.attempt <= MAX_ATTEMPT:
        parser.error("--attempt is invalid")
    require_local_root()
    await prepare_database()
    request_token = bind_request_id(f"req_heartbeat_upgrade_{uuid4().hex}")
    audit_tokens = initialize_audit_context(
        "POST", "/internal/nodes/legacy-heartbeat-upgrade"
    )
    bind_audit_principal(
        LAUNCH_TASK_CREATOR,
        "local_root",
        roles=("platform_admin", "system"),
    )
    try:
        with LocalRunnerLock():
            stage_runner()
            result = await queue(args.node_id, args.attempt)
        print(json.dumps(result, separators=(",", ":")))
    finally:
        reset_audit_context(audit_tokens)
        reset_request_id(request_token)
        await engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
