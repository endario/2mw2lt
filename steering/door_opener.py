"""The one HTTP client every door and console request goes out on: direct, following no redirect,
sending no `Connection: close`, trusting the roots this Python can find, and naming the client. It
has no import side effects and imports nothing of the repository, so a script run as root from a
bare stage (steering/host/darwin/fleet_mac.py) carries it as it is."""
from __future__ import annotations

import http.client
import subprocess
import sys
from pathlib import Path
import urllib.request


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # a redirect would carry the door's headers to another origin


class _Unclosed(http.client.HTTPSConnection):
    """Sends no `Connection: close`, which urllib puts on every request. Measured on 2026-10-10:
    through the console's Cloudflare tunnel an answer to a request carrying it was cut short or
    lost, on nearly every request from a distant client; without it, none was. The client still
    closes the connection once the answer is read."""

    def putheader(self, header, *values):
        if header.lower() != "connection":
            super().putheader(header, *values)


class _UnclosedHTTPS(urllib.request.HTTPSHandler):
    def https_open(self, req):
        # Built on first use, not at import: on a Mac without certifi it runs `security`.
        if not getattr(self, "_trusted", False):
            self._context, self._trusted = _ssl_context(), True
        return self.do_open(_Unclosed, req, context=self._context)


def _ssl_context():
    """A Python whose OpenSSL bundle was never installed trusts nothing (#3324): certifi's roots
    where present, else the Mac's own through truststore or the system keychains."""
    import ssl
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        pass
    except Exception as e:  # a broken bundle falls through to the next source
        print(f"door: certifi's roots were not loaded ({type(e).__name__}: {e})", file=sys.stderr)
    if sys.platform != "darwin":
        return ssl.create_default_context()
    try:
        import truststore  # type: ignore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except ImportError:
        pass
    except Exception as e:
        print(f"door: truststore's context was not built ({type(e).__name__}: {e})", file=sys.stderr)
    context = ssl.create_default_context()
    try:
        # Sized for a loaded Mac, as local_workspace.LOCAL_READ_SECONDS is. This module carries bare, so it
        # names its own number rather than import that one.
        roots = subprocess.run(["security", "find-certificate", "-a", "-p",
                                "/System/Library/Keychains/SystemRootCertificates.keychain",
                                "/Library/Keychains/System.keychain"],
                               capture_output=True, timeout=30, check=True).stdout.decode()
        context.load_verify_locations(cadata=roots)
    except subprocess.TimeoutExpired as e:
        # Without the roots TLS to the door fails to verify, and that failure names no cause: say this one.
        print(f"door: reading the system's root certificates took longer than {e.timeout:g}s; the machine is "
              "busy, so TLS to the door may fail to verify until it is run again", file=sys.stderr)
    except (OSError, subprocess.SubprocessError, ssl.SSLError, ValueError) as e:
        print(f"door: the system's root certificates were not loaded ({type(e).__name__}: {e})", file=sys.stderr)
    return context


# The proxy environment on a developer machine hijacks loopback and tailnet traffic (doc 08), and
# a system proxy drops TLS to the console's own hosts; so the door and the console are always
# reached directly, like the mirror's homeserver. Every client of either uses this opener.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect(), _UnclosedHTTPS())


def _version() -> str:
    try:
        return (Path(__file__).resolve().parents[1] / "version.txt").read_text().strip() or "unknown"
    except (OSError, UnicodeDecodeError):
        return "unknown"


def client(component: str) -> str:
    """The User-Agent of one of our clients. Every client we ship names itself and its version (#5388):
    the edge refuses a door or console request from any other, as Cloudflare refused urllib's own
    `Python-urllib/<version>` (1010)."""
    return f"2mw2lt-{component}/{_version()} (python)"
