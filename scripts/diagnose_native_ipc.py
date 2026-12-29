"""Run from the extracted kit's python.exe on a Windows lab console, before install."""
import ctypes
import hashlib
import os
from pathlib import Path
import sys
import unittest
import uuid

import win32api
import win32con
import win32security
import win32ts

from agent.ogk_agent.ipc import client, security, server

ROOT = Path(__file__).resolve().parents[1]
KIT = Path(sys.executable).resolve().parents[1]


def token_flag(token, info):
    value = ctypes.c_ulong()
    size = ctypes.c_ulong()
    if not ctypes.windll.advapi32.GetTokenInformation(
        ctypes.c_void_p(int(token)), info, ctypes.byref(value),
        ctypes.sizeof(value), ctypes.byref(size)
    ):
        raise ctypes.WinError()
    return value.value


def check_access(handle):
    """Read the kernel object's descriptor; never change its owner or DACL."""
    import ntsecuritycon as rights

    flags = (win32security.OWNER_SECURITY_INFORMATION | win32security.GROUP_SECURITY_INFORMATION
             | win32security.DACL_SECURITY_INFORMATION)
    descriptor = win32security.GetSecurityInfo(handle, win32security.SE_KERNEL_OBJECT, flags)
    acl = descriptor.GetSecurityDescriptorDacl()
    sid = security.get_process_user_sid()
    masks = []
    for index in range(acl.GetAceCount()):
        header, mask, trustee = acl.GetAce(index)
        if header[0] == 0 and win32security.ConvertSidToStringSid(trustee) == sid:
            masks.append(hex(mask))
    print("matching allow masks", masks)
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(),
                                           win32con.TOKEN_DUPLICATE | win32con.TOKEN_QUERY)
    try:
        copy = win32security.DuplicateToken(token, win32security.SecurityImpersonation)
        try:
            mapping = (ctypes.c_ulong * 4)(rights.FILE_GENERIC_READ, rights.FILE_GENERIC_WRITE,
                                           rights.FILE_GENERIC_EXECUTE, rights.FILE_ALL_ACCESS)
            privileges = ctypes.create_string_buffer(4096)
            length = ctypes.c_ulong(len(privileges))
            granted = ctypes.c_ulong()
            allowed = ctypes.c_int()
            if not ctypes.windll.advapi32.AccessCheck(
                bytes(descriptor), ctypes.c_void_p(int(copy)),
                security.PIPE_CLIENT_ACCESS, mapping, privileges, ctypes.byref(length),
                ctypes.byref(granted), ctypes.byref(allowed)
            ):
                raise ctypes.WinError()
            print("AccessCheck allowed", allowed.value, "granted", hex(granted.value))
        finally:
            copy.Close()
    finally:
        token.Close()


def probe(prefix):
    name = client.LOCAL_PIPE_PREFIX + prefix + "ogk-check-" + uuid.uuid4().hex
    stage = "listen"
    listener = None
    try:
        listener = server.SecurePipeListener(name, security.get_process_user_sid())
        try:
            check_access(listener._handles[0])
        except Exception as exc:
            print("AccessCheck unavailable", exc)
        stage = "open"
        with client.connect_pipe(name) as peer:
            stage = "accept"
            with listener.accept() as local:
                stage = "transfer"
                peer.send_bytes(b"ipc")
                if not local.poll(2) or local.recv_bytes() != b"ipc":
                    raise RuntimeError("missing message")
                stage = "authorize"
                listener.authorize(local)
                stage = "reply"
                local.send_bytes(b"ok")
                if not peer.poll(2) or peer.recv_bytes() != b"ok":
                    raise RuntimeError("missing reply")
        print(prefix or "default", "roundtrip OK")
        return True
    except Exception as error:
        cause = error.__cause__ or error
        print(prefix or "default", stage, getattr(cause, "funcname", "-"),
              getattr(cause, "winerror", "-"), str(cause))
        return False
    finally:
        if listener is not None:
            listener.close()


def main():
    print("Windows build", sys.getwindowsversion().build, "Python", sys.version.split()[0])
    for module in (client, security, server):
        source = Path(module.__file__).resolve()
        relative = source.relative_to(KIT)
        if relative.parts[0] != "agent" or source.read_bytes() != (ROOT / relative).read_bytes():
            raise RuntimeError("Use matching packaged runtime and source")
        print(relative, hashlib.sha256(source.read_bytes()).hexdigest())
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        container = token_flag(token, 29)
        session = win32security.GetTokenInformation(token, win32security.TokenSessionId)
        print("AppContainer", container, "Elevated", token_flag(token, 20),
              "Session", session, "Console", win32ts.WTSGetActiveConsoleSessionId())
    finally:
        token.Close()
    print("client mask", hex(security.PIPE_CLIENT_ACCESS))
    success = probe("")
    if container:
        probe("LOCAL\\")
    os.environ["OGK_RUN_NATIVE_TESTS"] = "1"
    tests = unittest.defaultTestLoader.discover(
        str(ROOT / "tests" / "agent"), pattern="test_secure_pipe_native.py")
    result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(tests)
    return int(not (success and result.testsRun == 3 and result.wasSuccessful() and not result.skipped))


if __name__ == "__main__":
    sys.stderr = sys.stdout
    sys.exit(main())
