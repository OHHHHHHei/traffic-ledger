"""Resolve a Mihomo connection to its observed owner without guessing from domains."""

import collections
import ctypes
import subprocess
from pathlib import Path

UNKNOWN = ("未知进程", "", 0, "unknown")
INTERNAL = ("Mihomo 内部", "", 0, "internal")


def process_role(process):
    if process == UNKNOWN[0]:
        return "unknown"
    if process == INTERNAL[0]:
        return "internal"
    if process.casefold() in {"magpie", "verge-mihomo", "mihomo", "clash"}:
        return "relay"
    return "app"


def endpoints(s):
    address, port = s.rsplit(":", 1)
    return address.strip("[]"), port


def socket_owners():
    # Only sockets are needed. -b skips filesystem stat/readlink calls; -w
    # suppresses the corresponding warnings emitted by macOS lsof.
    result = subprocess.run(
        ["/usr/sbin/lsof", "-nPbw", "-iTCP", "-iUDP", "-FpcPn"],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    owners = collections.defaultdict(set)
    pid = 0
    name = proto = ""
    for line in result.stdout.splitlines():
        if line.startswith("p"):
            pid = int(line[1:])
        elif line.startswith("c"):
            name = line[1:]
        elif line.startswith("P"):
            proto = line[1:].lower()
        elif line.startswith("n") and "->" in line:
            try:
                src, dst = line[1:].split("->")
                sip, sp = endpoints(src)
                dip, dp = endpoints(dst)
            except ValueError:
                continue
            owners[(proto, sip, sp, dip, dp)].add((pid, name))
    return owners


try:
    LIBPROC = ctypes.CDLL("/usr/lib/libproc.dylib")
except OSError:
    LIBPROC = None


def pid_path(pid):
    if not LIBPROC:
        return ""
    buf = ctypes.create_string_buffer(4096)
    return (
        buf.value.decode(errors="replace")
        if LIBPROC.proc_pidpath(pid, buf, 4096) > 0
        else ""
    )


def identify(m, owners):
    if m.get("type") == "Inner":
        return INTERNAL
    if m.get("processPath") or m.get("process"):
        return (
            m.get("process") or Path(m["processPath"]).name,
            m.get("processPath", ""),
            0,
            "mihomo",
        )
    if not owners:
        return UNKNOWN

    # An HTTP(S) proxy client connects to the local listener's port. The remote
    # service port generally differs. Never mix addresses and ports across pairs.
    port = str(m.get("destinationPort", ""))
    inbound_port = str(m.get("inboundPort") or port)
    destinations = (
        (m.get("inboundIP"), port if inbound_port == "0" else inbound_port),
        (m.get("destinationIP"), port),
    )
    source = (
        m.get("network", "").lower(),
        m.get("sourceIP", ""),
        str(m.get("sourcePort", "")),
    )
    found = set()
    for address, target_port in destinations:
        if address and target_port:
            found.update(owners.get((*source, address, target_port), ()))
    if len(found) == 1:
        pid, name = next(iter(found))
        return name, pid_path(pid), pid, "socket-exact"
    return UNKNOWN
