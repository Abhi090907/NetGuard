"""Real probes: ICMP, TCP and HTTP over an authorised network.

These are the only components in the monitoring pipeline that touch a network.
They are constructed **only** by `factory.build_probes` when
`MONITORING_MODE=live`, and each one re-checks the target against the authorised
CIDR before doing anything. Two independent gates, because "the config said so"
is not a safety mechanism.

They never raise for ordinary failures — a refused connection or a closed port is
an *outcome*, not an exception. Only authorisation failures raise, because those
are configuration bugs that must be loud.
"""

from __future__ import annotations

import ipaddress
import platform
import re
import socket
import subprocess
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

from app.core.logging import get_logger
from app.models.enums import ProbeStatus, ProbeType
from app.monitoring.errors import UnauthorisedTargetError
from app.monitoring.models import ProbeOutcome, ProbeTarget

logger = get_logger(__name__)

_RTT_RE = re.compile(r"time[=<]\s*([\d.]+)\s*ms", re.IGNORECASE)
_USER_AGENT = "NetGuard/0.3 (local network monitor)"


class _NetworkProbe:
    """Shared authorisation gate for real probes."""

    simulated = False

    def __init__(self, authorised_network: ipaddress.IPv4Network) -> None:
        self.authorised_network = authorised_network

    def _assert_authorised(self, address: str | None) -> ipaddress.IPv4Address:
        if not address:
            raise UnauthorisedTargetError("target has no address to probe")

        try:
            ip = ipaddress.ip_address(address)
        except ValueError as exc:
            raise UnauthorisedTargetError(
                f"{address!r} is not an IP literal; live probes refuse DNS names because "
                "a name can resolve outside the authorised range"
            ) from exc

        if ip not in self.authorised_network:
            raise UnauthorisedTargetError(
                f"refusing to probe {ip}: outside the authorised network "
                f"{self.authorised_network}"
            )
        return ip  # type: ignore[return-value]


class IcmpProbe(_NetworkProbe):
    """Round-trip time and packet loss via the platform `ping` binary."""

    probe_type = ProbeType.ICMP

    def __init__(self, authorised_network: ipaddress.IPv4Network, ping_path: str = "ping") -> None:
        super().__init__(authorised_network)
        self.ping_path = ping_path
        self._windows = platform.system().lower().startswith("win")

    def _argv(self, ip: str, count: int, timeout_ms: int) -> list[str]:
        if self._windows:
            return [self.ping_path, "-n", str(count), "-w", str(timeout_ms), ip]
        # POSIX ping takes a whole-second timeout.
        return [self.ping_path, "-c", str(count), "-W", str(max(1, round(timeout_ms / 1000))), ip]

    def run(self, target: ProbeTarget) -> ProbeOutcome:
        ip = str(self._assert_authorised(target.ip_address))
        count = max(1, target.packet_count)
        argv = self._argv(ip, count, target.timeout_ms)

        try:
            completed = subprocess.run(  # noqa: S603 - argv list, shell=False
                argv,
                capture_output=True,
                text=True,
                timeout=timeout_ms_total(count, target.timeout_ms),
                check=False,
                shell=False,
            )
        except FileNotFoundError as exc:
            raise UnauthorisedTargetError(f"ping binary not found: {self.ping_path}") from exc
        except subprocess.TimeoutExpired:
            return ProbeOutcome(
                probe_type=self.probe_type,
                status=ProbeStatus.TIMEOUT,
                packet_loss_pct=100.0,
                detail={"packets_sent": count, "packets_received": 0, "error": "ping timed out"},
            )

        output = f"{completed.stdout}\n{completed.stderr}"
        rtts = [float(match) for match in _RTT_RE.findall(output)]
        received = min(len(rtts), count)
        loss_pct = round((count - received) / count * 100.0, 1)
        latency = round(sum(rtts) / len(rtts), 2) if rtts else None

        if received > 0:
            status = ProbeStatus.SUCCESS
        elif "unreachable" in output.lower():
            status = ProbeStatus.FAILURE
        else:
            status = ProbeStatus.TIMEOUT

        return ProbeOutcome(
            probe_type=self.probe_type,
            status=status,
            latency_ms=latency,
            packet_loss_pct=loss_pct,
            detail={
                "packets_sent": count,
                "packets_received": received,
                "command": argv[0],
                "exit_code": completed.returncode,
            },
        )


class TcpProbe(_NetworkProbe):
    """Connect/disconnect timing against one port."""

    probe_type = ProbeType.TCP

    def run(self, target: ProbeTarget) -> ProbeOutcome:
        ip = str(self._assert_authorised(target.ip_address))
        if target.port is None:
            raise UnauthorisedTargetError("TCP probe requires a port")

        started = time.perf_counter()
        status: ProbeStatus
        error: str | None = None

        try:
            with socket.create_connection((ip, target.port), timeout=target.timeout_ms / 1000):
                status = ProbeStatus.SUCCESS
        except TimeoutError:
            status = ProbeStatus.TIMEOUT
            error = "connection timed out"
        except OSError as exc:
            status = ProbeStatus.FAILURE
            error = str(exc)

        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        detail = {"port": target.port, "timeout_ms": target.timeout_ms}
        if error:
            detail["error"] = error

        return ProbeOutcome(
            probe_type=self.probe_type,
            status=status,
            latency_ms=elapsed_ms,
            detail=detail,
        )


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse to follow redirects.

    A redirect can point anywhere, including outside the authorised range, which
    would turn a "local endpoint check" into an outbound request to a host nobody
    authorised. The response is still recorded; it is simply not chased.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, D102
        return None


class HttpProbe(_NetworkProbe):
    """Endpoint health: status code and response time."""

    probe_type = ProbeType.HTTP

    def __init__(self, authorised_network: ipaddress.IPv4Network) -> None:
        super().__init__(authorised_network)
        # An empty proxy map is deliberate: inheriting a corporate HTTP proxy
        # would send monitoring traffic off-host and outside the authorised range.
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _NoRedirect()
        )

    def run(self, target: ProbeTarget) -> ProbeOutcome:
        if not target.url:
            raise UnauthorisedTargetError("HTTP probe requires a URL")

        parsed = urlparse(target.url)
        if parsed.scheme not in ("http", "https"):
            raise UnauthorisedTargetError(f"unsupported URL scheme in {target.url!r}")
        self._assert_authorised(parsed.hostname)

        request = urllib.request.Request(
            target.url,
            method="GET",
            headers={"User-Agent": _USER_AGENT, "Accept": "*/*"},
        )

        started = time.perf_counter()
        status_code: int | None = None
        status: ProbeStatus
        error: str | None = None

        try:
            with self._opener.open(request, timeout=target.timeout_ms / 1000) as response:
                status_code = response.status
                response.read(1024)  # bounded read; never the whole body
        except urllib.error.HTTPError as exc:
            # 4xx/5xx (and unfollowed 3xx) arrive here with a usable code.
            status_code = exc.code
        except TimeoutError:
            status = ProbeStatus.TIMEOUT
            error = "request timed out"
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                status = ProbeStatus.TIMEOUT
                error = "request timed out"
            else:
                status = ProbeStatus.FAILURE
                error = str(exc.reason)
        except OSError as exc:
            status = ProbeStatus.FAILURE
            error = str(exc)
        else:
            status = ProbeStatus.SUCCESS

        if status_code is not None:
            status = ProbeStatus.SUCCESS if 200 <= status_code < 400 else ProbeStatus.FAILURE

        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        detail: dict[str, object] = {"url": target.url, "status_code": status_code}
        if error:
            detail["error"] = error

        return ProbeOutcome(
            probe_type=self.probe_type,
            status=status,
            latency_ms=elapsed_ms,
            detail=detail,
        )


def timeout_ms_total(count: int, per_probe_ms: int) -> float:
    """Budget for a whole ICMP run, with headroom for process start-up."""
    return (count * per_probe_ms) / 1000 + 5.0
