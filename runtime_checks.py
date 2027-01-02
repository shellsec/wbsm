"""Read-only execution inventory and managed API component upgrades."""
import getpass
import hashlib
from contextlib import closing, contextmanager
from pathlib import Path
import shutil
import socket
import sqlite3
import tempfile
import time

# SHA-256 of LF-normalized, unmodified API scripts from project releases.
RELEASES = {
    "af9d2c3eed26632de090547b958f47a57aee7d7ad9ef7220e343069db2f81051": "1.3.111",
    "f4f2f3983fd714cbef12feb9c53daca8885e9eb7b4e4d8804778c5b3c899ef74": "1.3.110",
    "71d7cc884150ca803a6cd5d8f279c68f9421a356c9a6416c5328b7e98359ecfc": "1.3.109",
    "2092a8480c54a51f4250b0ad6301e062acfd611cf46ed87909a564fd4ae2c07e": "1.3.108",
    "438ad955911f73ef02796e748cb68faf74d8868330971422fb68364174f061af": "1.3.107",
    "f0eb4c0e11f7cedb6444e2a01af88f213412db88bf3002d4b05470a28f00e905": "1.3.106",
    "a246f88d2847e5fd7ea4962a834e6d96634420612caf4baef081c416af8a7d0f": "1.3.105",
    "3cb4352656f5af284f476cb12f1f97173d557f594afb9786887b5e42acbca7e7": "1.3.104",
    "7e62738a27162696f15e22193bfe0506b4bf81df99d005019b388e4a271a6412": "1.3.103",
    "2bed0d5bd8e377abdb1a7dd9ad4cc3ae10efc011c1c6ab1d6eedb39c0fb88412": "1.3.102",
    "32e32b5d3ee40de46618bf1729958ee53b318a967c98b2916ff39c9851b774a5": "1.3.101",
    "33b4a1bad41626443a3aa40bad47c047e00831d751e66551cd8bfe4c7f279f3d": "1.3.100",
    "e9a9c59256ebcd73e668e28e5b022c2d49a866c99f66b9e22f090b965fe60ade": "1.3.99",
    "bac45730067b47433e9d5a41a1d60d6eed0593ea23984aeb9a14d2a5ed48e371": "1.3.98",
    "7715b43343a12b6a62cf88247f4a8718af55d2d67e7efbdee1d1a510d3dad062": "1.3.97",
    "2b497b58f68095324114f938821de54b6c225a8ae45bc34af04fb400b813400d": "1.3.96",
    "505f7c02e49e28b23bf57c9b10f986c489c60eb1535eea5681c603c8c0bc1f51": "1.3.95",
    "3f63532b9dbffe9b56f8ea729e43dcf6bbdc37bbccc72658556e0ea232dd4d3c": "1.3.94",
    "dc55b00ce25af7ed5ca6e3f98008c4950ec0f632cb3992a903e2b4e91338276c": "1.3.93",
    "00b531f6245554f6951627d8efa53e6b2f2ad414e33ffa3cc8cb7809e2232ba7": "1.3.92",
    "73a54b0f7fd86ccc030c5869290691d3bca1f1ddfb37d4f29a7fb017721b8c2d": "1.3.91",
    "d67918d9ce7e18478f34a5c800825d858afb35b4900f54701b6849ebce70a301": "1.3.90",
    "ddc528fe7177896dd8b8c813447536ee9e230cea2c9bcb6d0309fe14af419fe5": "1.3.89",
    "39447d9c39914a94b9f5fd171ef716a22b67ab4641e4298ccc5300b4a9a47bf4": "1.3.88",
    "8d7694c261f2f334d5b3342976210a7f239a43933e610f71560169460c115a61": "1.3.87",
    "79dcccb7e32bdf81d5ca43dd72b9206f446a8817d7575712d027b2dc62bb8a10": "1.3.86",
    "2b9a627cbf4b3ff9c514867f526fb12e106d10ed106c2dd146f8ec607bdfd997": "1.3.85",
    "4a06362a65742ad6efdeb11b23d14be6cc2fe3e23fea0e8edd095cabb5c327c8": "1.3.84",
    "559637552caa20986173ac96502b1300471073e947840651dee80815108b6753": "1.3.83",
    "37d2db4c5405d40e5a497d0ecaa0ac87c28fbddd08f059fd32cf0276850b9e69": "1.3.82",
    "11d80cfcd77a9a5348c1bb3a2d1d3a3c550fafdcd5ba76176e577a7eb9113aef": "1.3.81",
    "f48e9e4b8e00c7a7a206d73a630f13eb351bd4524a8b3c37057a7ae3ab26c4c9": "1.3.80",
    "f41b280d0f46d1658afeddb340faea87b13d8408c8195564f48a9870d5664695": "1.3.79",
    "fd6af15e2ae7b2b230a3279bb1f9fea02e5053f403dbf50aeb3862b433d2a92c": "1.3.78",
    "2e0b5be6c2aee21f8cc65a239cfb82174ce2f7f9581cddb63dffb83dfd8d2d66": "1.3.77",
    "d064a8adacabd28c7f1384d3906212810eb0b1b2ad0a9662008b1ab71fc12743": "1.3.76",
    "5752e41188b364002c02298c3e90f9d4fbaf90d10edf381da47f44bbd7e8c4a8": "1.3.75",
    "4b2a63bc2e17e7cc430fcabd1b9b4173628700d73da96d115ab4f71659c7ea4c": "1.3.74",
    "2ad09db4329c90877c90002090204ee221ccfa4e4f08f26162159951a43c0381": "1.3.73",
    "860073bea90e85f728c38b7a5afd4836110604c2ee95aa4e2c383a996847029a": "1.3.72",
    "c8054e2d58a9fe7a15dde8d2823b25277b41653121c080e93068273b8cc05e7b": "1.3.71",
    "00712c1ac974d9a0c3ac0b57a45550f335b44e3426960606732585edcfe0fd06": "1.3.69",
    "3827ac9a441c433f5a398ef7e0e1cb98af119940624eeaa72b4872195f4842cc": "1.3.68",
    "22c398bf5eda6e9ef3d8363273033c5375d2e3ad8c2856c9f7c649e5bc66f314": "1.3.67",
    "1790fff28385d9f08e7bc84f90c3bf5ca86f29530e28bb25d8659bff4df634ac": "1.3.66",
    "3c408a159fb7e60767786ae2810934aa57224f6fdf77b6fb7e71570d3d5b39fb": "1.3.65",
    "bf268baf1b2af4adb5d6c290f5d7545a751015bb224d3b6e642b532e7c1dbf43": "1.3.64",
    "6eac04b5aabff4a2eaa48d148ff2e22ab96fa91d67636ef80f596c6939f9047d": "1.3.63",
    "e45a5b9152ea0bfe8806ea629e12bfd96f47323d078d87818c99fe45c38ed8c3": "1.3.62",
    "3e1152e1d132dd73d9f699c40e9510c35fbe57aa3be1d99013d22864bc15c462": "1.3.61",
    "653dcd54e48fa7f24446dc2d34ffd60d71130a209702011b6873fa0a9e95ef89": "1.3.60",
    "d4808d0ab7256fc60f82564621ebbc4c430036be67d7a57a3b1ca8d461019732": "1.3.59",
    "bdd0ae81fd34afce37d409b08f73a66484f2faf190534132e648dc5d7f4d680b": "1.3.58",
    "6983905b3e21bdc6c045dc131ea0c927f4d6f3e220b33940c0ec694ecec19997": "1.3.57",
    "e3e2787827509e4dafad676587fb842a67df776bbc5a1b66c892222c66e5105a": "1.3.56",
    "618af63463d4bec3f04ee2321325c3f60dd273ed7975cbd9ac3a72c8341dbbcc": "1.3.55",
    "f27908629c9df3d7ccc2edc66efd1939e15420938a29f34e69b340d9050e30b5": "1.3.54",
    "24f59282d7ada7dac9336acbfdc1c14a86b8b5a47e6839bcdc98bc7cde3b69da": "1.3.53",
    "42be28fff0e1bc6f4c7be5858e55a37a3509eb4c3fd443dac1eb842126b257b9": "1.3.52",
    "bcd9ae500f1a20d8960d21f423f8dfa346337e4649fd0b36d7fc5c06039747ff": "1.3.51",
    "6e4dd8895bef0bed9aaaa1b7d227c0364a7f3f0cc5da9fa0245284c77f8e9676": "1.3.50",
    "9d622299de072acd4f93971fba4b5c32c3df53f0f5840d387fe888948b1b491f": "1.3.49",
    "5e4d61f064922088c4177e951008351e04d9215f9be1ba988aef22bfb94d6f58": "1.3.48",
    "015ef8c64e54dbf5389a8b892932b33ea1b9ed7266f181604d8b0388c9edbcc4": "1.3.47",
    "49ba2f8b3e28c4fcec3637b2bd7db96a3820ac67080d5483d133f0103ec1058d": "1.3.46",
    "0069ad43990ac4d47340a23a09b3ef54b06569fbb3e032009679b76971817174": "1.3.45",
    "cf0b0ffa77e164365de3e0bfeb5e50dfdaae8e952a99a13ebf5efbd5b4cd83ad": "1.3.44",
    "b267c9ef3eafa84a3a80da3d31020645cf863c8249f0b333d4c66eedb379dadc": "1.3.43",
    "d17120cb58f14895054c00a1ab50b1d7e22cf8db9a62c15acd154a3d6f212ea5": "1.3.42",
    "fd0b41f62b4ac49532201321d87c4578f21ac250a737a4c842ea527100511193": "1.3.41",
    "bce688f00ba957eb17e3fb92d9286aa00b0899add5afab03403270a79521a3cd": "1.3.40",
    "e8266135158f21c8030ff4741594fd1590b571a8cb0f7b3f103f68c9513d4b73": "1.3.39",
    "a487d3e5630c3f1f2d66f0cc88b5d9fb4dea974d246ec496834c01accee4b423": "1.3.38",
    "aa2d4e99ed18c117a54a335c297d62b549583d4475b66b7bbfc53937f0ed90ca": "1.3.37",
    "41017d3bc1e0fc393b06f8c1e438ce2a13dc7010bce669033d9ae8c426f4d0bc": "1.3.36",
    "61d3ef11c1970b1062cb6484a93ede311d0b1242dd64ee7503c79dbcca73edf3": "1.3.35",
    "d403973e45e83c9162cee5fd9db3621f137b4ff2da85fc1c45545d0f73dc0954": "1.3.34",
    "ad652d98170a661f1bb82fef864757fb15bda5fad90b5e76ad1a1bfe915a1adc": "1.3.33",
}


def digest(data):
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def component(target, bundled):
    if not bundled.is_file():
        return {"status": "unavailable"}
    expected = digest(bundled.read_bytes())
    result = {"bundledSha256": expected}
    if target.is_symlink():
        return dict(result, status="custom")
    if not target.exists():
        return dict(result, status="missing")
    current = digest(target.read_bytes())
    status = "current" if current == expected else "upgrade" if current in RELEASES else "custom"
    return dict(result, status=status, sha256=current, release=RELEASES.get(current))


def replace_bytes(target, data):
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        tmp = Path(stream.name)
    try:
        tmp.write_bytes(data)
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)


def synchronize(target, bundled, restore, *, running, stop, launch, healthy):
    """Caller holds the instance upgrade lock. Never auto-replace an unknown script."""
    before = component(target, bundled)
    if before["status"] != "upgrade":
        return before
    original = target.read_bytes()
    backup = None
    process = None
    stopped = False
    try:
        compile(bundled.read_bytes(), str(target), "exec")
        if running:
            stop()
            stopped = True
        if target.read_bytes() != original or component(target, bundled) != before:
            raise RuntimeError("API script changed during update")
        backup = restore(bundled.parent, target)
        if not backup or backup.read_bytes() != original or component(target, bundled)["status"] != "current":
            raise RuntimeError("API backup or update verification failed")
        if running:
            process = launch()
            if not process or not healthy(process):
                raise RuntimeError("New API failed health check")
        return {"status": "updated", "backup": backup.name, "process": process}
    except Exception as error:
        if process and process.poll() is None:
            process.terminate()
            process.wait(timeout=5)
        if backup and target.read_bytes() == bundled.read_bytes():
            replace_bytes(target, backup.read_bytes())
        if stopped and target.read_bytes() == original:
            previous = launch()
            if not previous or not healthy(previous):
                raise RuntimeError("Check API process after rollback") from error
        raise


def windows_file_version(path):
    """Read PE metadata without executing anything resolved from PATH."""
    import ctypes
    if not path or not hasattr(ctypes, "windll"):
        return None
    api = ctypes.windll.version
    size = api.GetFileVersionInfoSizeW(str(path), None)
    if not 0 < size < 4_194_304:
        return None
    data = ctypes.create_string_buffer(size)
    result = ctypes.POINTER(ctypes.c_uint32)()
    length = ctypes.c_uint()
    if (api.GetFileVersionInfoW(str(path), 0, size, data)
            and api.VerQueryValueW(data, "\\", ctypes.byref(result), ctypes.byref(length))
            and length.value >= 16 and result[0] == 0xFEEF04BD):
        return ".".join(str(x) for x in (result[2] >> 16, result[2] & 65535, result[3] >> 16, result[3] & 65535))
    return None


def inventory(core):
    root = core.CONFIG_PATH.parent
    runtime = Path(getattr(core.sys, "_MEIPASS", root))
    tools = {}
    for name in ("python", "pwsh", "powershell", "node", "git", "docker", "ssh", "sftp", "tailscale"):
        file = shutil.which(name)
        tools[name] = {"status": "detected" if file else "not-on-path", "version": windows_file_version(file)}
    info = {"host": socket.gethostname(), "instance": root.name, "checkedAt": time.time(),
            "executionAccount": getpass.getuser(), "tools": tools, "freeBytes": shutil.disk_usage(root).free,
            "apiScript": component(root / core.API_SERVER_SCRIPT_NAME, runtime / core.API_SERVER_SCRIPT_NAME),
            "ssh": {"status": "unknown"}, "browser": {"status": "unknown"}}
    info["wbsmVersion"] = core.__version__
    if core.sys.platform == "win32":
        import remote_access
        import browser_runtime
        info["browsers"] = [{"name": file.name, "version": windows_file_version(file)}
                            for file in browser_runtime.system_browsers()]
        if core.HAS_PSUTIL:
            info["executionAccount"] = core.psutil.Process().username()
        connection = remote_access._load_connection_info() or {}
        account = connection.get("account")
        ssh = {"account": account, "ports": connection.get("ports", []),
               "configuredDirectories": connection.get("directories", []),
               "loginVerified": None, "sftpVerified": None, "effectivePermissions": "unverified"}
        try:
            ssh["service"] = core.psutil.win_service_get("sshd").status()
        except Exception:
            ssh["service"] = "unknown"
        ssh["enabled"] = connection.get("enabled") is True
        info["ssh"] = ssh
        info["desktop"] = remote_access.cua_session.inventory(account)
        info["desktop"]["windowsMcpInstalled"] = remote_access.desktop_mcp.is_ready(remote_access._desktop_mcp_root())
        if account:
            try:
                handoff = remote_access._browser_handoff(account)
                info["browser"] = {k: handoff[k] for k in ("status", "playwrightVersion") if k in handoff}
            except (ValueError, OSError, KeyError):
                pass
    return info


def describe(info, tr):
    ssh = info["ssh"]
    versions = [name + " " + (tool["version"] or "") for name, tool in info["tools"].items() if tool["status"] == "detected"]
    missing = [name for name, tool in info["tools"].items() if tool["status"] != "detected"]
    return "\n".join([
        f'{info["host"]} · WBSM {info["wbsmVersion"]} · {info["instance"]}',
        tr("执行账号", "Execution account") + f'  {info["executionAccount"]}    {info["freeBytes"] / 2**30:.1f} GiB ' + tr("可用", "free"),
        tr("已发现", "Detected") + "  " + ", ".join(versions),
        tr("PATH 未发现", "Not in PATH") + "  " + (", ".join(missing) or "—"),
        f'SSH  {ssh.get("account") or "—"} · {ssh.get("service", "unknown")}    Playwright  {info["browser"]["status"]}',
        'Cua Driver  ' + info.get("desktop",{}).get("status","—"),
        tr("SSH 登录、SFTP 及远程账号实际权限需要单独验证。", "Verify SSH, SFTP and remote account permissions separately."),
    ])


def check_started(core, process, port):
    import http.client
    import json
    deadline = time.monotonic() + 12
    def alive():
        return process.poll() is None if hasattr(process, "poll") else process.is_running()

    while alive() and time.monotonic() < deadline:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
        try:
            connection.request("GET", "/health")
            response = connection.getresponse()
            if response.status == 200 and json.loads(response.read(8192)).get("status") == "ok":
                owned = {process.pid, *core.get_process_tree_pids(process.pid)}
                if any(c.pid in owned and c.laddr.port == port and c.status == "LISTEN"
                       for c in core.psutil.net_connections(kind="tcp")):
                    return True
        except (OSError, ValueError, http.client.HTTPException, core.psutil.Error):
            pass
        finally:
            connection.close()
        time.sleep(.25)
    return False


@contextmanager
def _api_lock(target):
    with closing(sqlite3.connect(Path(target).with_name("api-sync.sqlite3"), timeout=1)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        yield


def restore_api(core, owner, scope, bundle, target):
    """Explicit restore also reloads a stale worker when the file is already current."""
    content = (bundle / target.name).read_bytes()
    compile(content, str(target), "exec")
    with _api_lock(target):
        pids = core.find_api_server_pids(owner)
        previous = core.read_api_server_launch_settings(str(target)) if pids and target.is_file() else None
        backup = core.restore_bundled_api_server_script(bundle, target)
        if target.read_bytes() != content:
            raise RuntimeError("API script changed during restore")
        try:
            result = _restart_managed_api(core, owner, scope, pids, previous=previous)
        except Exception:
            # The file has already been restored. Preserve its backup location
            # even if Windows denies access to the running process.
            result = {"status": "failed"}
        return dict(result, backup=backup)


def restart_api_after_auth(core, owner, scope, auth):
    pids = core.find_api_server_pids(owner)
    if not pids:
        return {"status": "stopped"}
    target = core.get_api_server_script_path()
    if not target:
        return {"status": "settings"}
    with _api_lock(target):
        return _restart_managed_api(core, owner, scope, pids, auth=auth)


def _restart_managed_api(core, owner, scope, pids, *, auth=None, previous=None):
    """Caller holds the instance lock. Restart only the observed API, never its jobs."""
    if not pids:
        return {"status": "stopped"}
    if len(pids) != 1 or not core.HAS_PSUTIL:
        return {"status": "ambiguous"}
    target = core.get_api_server_script_path()
    if not target or not core.default_python_executable():
        return {"status": "settings"}
    process = core.psutil.Process(pids[0])
    cmd = process.cmdline()
    # The running process still has the *old* authentication flags. Never
    # silently discard an explicit --port, --api-key or other custom option.
    if len(cmd) < 2:
        return {"status": "custom"}
    script = Path(cmd[1])
    if not script.is_absolute():
        script = Path(process.cwd()) / script
    args = cmd[2:]
    if script.resolve() != Path(target).resolve() or (args and not (
            args[:2] == ["--docs", "--host"] and len(args) >= 3
            and args[2] in core.API_BIND_HOSTS.values()
            and args[3:] in ([], ["--no-auth"], ["--allow-default-key"]))):
        return {"status": "custom"}

    settings = core.read_api_server_launch_settings(target)
    expected = core.api_server_launch_args(scope, settings)
    if expected is None or scope not in core.API_BIND_HOSTS:
        return {"status": "settings"}
    if auth is None:
        # Restoring a custom script must not silently switch ports, keys or binding.
        if previous is not None and previous != settings:
            return {"status": "settings"}
        if args != expected:
            return {"status": "custom"}
    elif settings["auth_enabled"] != auth["enabled"] or core.load_api_config().get("auth") != auth:
        return {"status": "settings"}
    if core.find_api_server_pids(owner) != pids or not process.is_running():
        return {"status": "changed"}
    # The Windows venv launcher has a Python child with identical argv.
    # Do not kill the whole tree: API-started user tasks can be descendants.
    servers = [process]
    for child in process.children():
        try:
            if child.cmdline()[1:] == cmd[1:]:
                servers.append(child)
        except core.psutil.NoSuchProcess:
            continue
    for server in reversed(servers):
        if server.is_running():
            server.terminate()
    if core.psutil.wait_procs(servers, timeout=5)[1] or core.find_api_server_pids(owner):
        return {"status": "stop-failed"}
    new = core.start_api_server(scope)
    if not new:
        return {"status": "start-failed"}
    ready = check_started(core, new, settings["port"])
    return {"status": "restarted" if ready else "unverified", "process": new}


def update_api(core, owner, scope):
    root = core.CONFIG_PATH.parent
    target = root / core.API_SERVER_SCRIPT_NAME
    bundle = Path(getattr(core.sys, "_MEIPASS", root)) / target.name
    if component(target, bundle)["status"] != "upgrade":
        return component(target, bundle)
    with _api_lock(target):
        pids = core.find_api_server_pids(owner)
        if not core.HAS_PSUTIL or len(pids) > 1:
            raise RuntimeError("Cannot identify a single API instance")
        settings = core.read_api_server_launch_settings(str(target))
        if pids:
            expected = core.api_server_launch_args(scope, settings)
            if expected is None or scope not in core.API_BIND_HOSTS:
                return {"status": "deferred", "reason": "settings"}
            cmd = core.psutil.Process(pids[0]).cmdline()
            # Check the entire argument list: an extra --port or --api-key
            # before --docs would be lost if we matched only the suffix.
            if (cmd[2:] != expected or not Path(cmd[1]).is_absolute()
                    or Path(cmd[1]).resolve() != target.resolve()):
                return {"status": "deferred", "reason": "arguments"}

        def stop():
            if core.find_api_server_pids(owner) != pids:
                raise RuntimeError("API process changed during update")
            if core.read_api_server_launch_settings(str(target)) != settings:
                raise RuntimeError("API settings changed during update")
            core.stop_api_server_processes(owner)
            if core.find_api_server_pids(owner):
                raise RuntimeError("Could not stop the API")

        return synchronize(target, bundle, core.restore_bundled_api_server_script, running=bool(pids),
                           stop=stop, launch=lambda: core.start_api_server(scope),
                           healthy=lambda process: check_started(core, process, settings["port"]))
