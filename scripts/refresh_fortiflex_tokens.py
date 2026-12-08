#!/usr/bin/env python3
"""Regenerate the FortiFlex VM tokens for the six demo units and write them into terraform.tfvars.

FortiFlex tokens are single use: once a VM has consumed its token, a rebuilt VM needs a fresh one. Run this after a
`terraform destroy` and before the next `terraform apply`:

  scripts/refresh_fortiflex_tokens.py             # regenerate all six tokens and update terraform/terraform.tfvars
  scripts/refresh_fortiflex_tokens.py --dry-run   # show the plan; no API calls, nothing is written
  scripts/refresh_fortiflex_tokens.py --only fmg faz
  scripts/refresh_fortiflex_tokens.py stop        # stop the six entitlements (after a terraform destroy)

It replaces the values of these settings in place, keeping the rest of the file (comments, order, alignment) as it is:

  site_a { primary_fortiflex_token, secondary_fortiflex_token }
  site_b { primary_fortiflex_token, secondary_fortiflex_token }
  fortimanager_fortiflex_token
  fortianalyzer_fortiflex_token

Each line must already be present and not commented out. That is checked before any token is regenerated, because a
regenerated token invalidates the old one.

Credentials: FORTIFLEX_USERNAME and FORTIFLEX_PASSWORD (or FORTIFLEX_ACCESS_USERNAME / FORTIFLEX_ACCESS_PASSWORD, the
names the Fortinet Ansible collection uses). If they are not set the script asks. They are never written to disk.

Entitlement serial numbers: scripts/fortiflex_serials.json (git-ignored; copy fortiflex_serials.json.example).

Standard library only.
"""
import argparse
import getpass
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
# python.org builds on macOS ship without a CA bundle; fall back to the system one (verification stays on)
if not os.environ.get("SSL_CERT_FILE") and os.path.exists("/etc/ssl/cert.pem"):
    os.environ["SSL_CERT_FILE"] = "/etc/ssl/cert.pem"

AUTH_URL = "https://customerapiauth.fortinet.com/api/v1/oauth/token/"
API = "https://support.fortinet.com/ES/api/fortiflex/v2/entitlements"

# unit -> (tfvars block it lives in, or None for a top-level setting, setting name)
UNITS = {
    "site_a_primary": ("site_a", "primary_fortiflex_token"),
    "site_a_secondary": ("site_a", "secondary_fortiflex_token"),
    "site_b_primary": ("site_b", "primary_fortiflex_token"),
    "site_b_secondary": ("site_b", "secondary_fortiflex_token"),
    "fmg": (None, "fortimanager_fortiflex_token"),
    "faz": (None, "fortianalyzer_fortiflex_token"),
}


def mask(token):
    return "..." + token[-4:] if token else "(none)"


# ---- terraform.tfvars ---------------------------------------------------------------------------------------------

def block_span(text, name):
    """(start, end) of the body of `name = { ... }`, or None. Braces inside strings are not expected in these blocks."""
    m = re.search(r"^%s\s*=\s*\{" % re.escape(name), text, re.M)
    if not m:
        return None
    depth, i = 1, m.end()
    while i < len(text) and depth:
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        i += 1
    return (m.end(), i - 1) if depth == 0 else None


def setting_re(setting):
    # an active (not commented) line:  setting = "value"
    return re.compile(r'^(?P<pre>[ \t]*%s[ \t]*=[ \t]*")(?P<val>[^"\n]*)(?P<post>")' % re.escape(setting), re.M)


def find_setting(text, unit):
    """(start, end) of the quoted value for the unit's setting, or None."""
    block, setting = UNITS[unit]
    lo, hi = 0, len(text)
    if block:
        span = block_span(text, block)
        if not span:
            return None
        lo, hi = span
    m = setting_re(setting).search(text, lo, hi)
    return (m.start("val"), m.end("val")) if m else None


def set_token(text, unit, token):
    span = find_setting(text, unit)
    if not span:
        raise KeyError(unit)
    return text[: span[0]] + token + text[span[1]:]


def write_atomic(path, text):
    """Write next to the target and rename over it, so an interrupted run cannot leave a half-written tfvars."""
    mode = os.stat(path).st_mode & 0o777
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tfvars-")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# ---- FortiFlex API ------------------------------------------------------------------------------------------------

def post_json(url, body, headers=None, timeout=30):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or "{}")
        except ValueError:
            return e.code, {}


def credentials():
    user = os.environ.get("FORTIFLEX_USERNAME") or os.environ.get("FORTIFLEX_ACCESS_USERNAME")
    pw = os.environ.get("FORTIFLEX_PASSWORD") or os.environ.get("FORTIFLEX_ACCESS_PASSWORD")
    if not user:
        user = input("FortiFlex username: ").strip()
    if not pw:
        pw = getpass.getpass("FortiFlex password: ")
    if not user or not pw:
        sys.exit("a FortiFlex username and password are required")
    return user, pw


def login(user, pw):
    status, body = post_json(AUTH_URL, {"username": user, "password": pw, "client_id": "flexvm", "grant_type": "password"})
    if status != 200 or "access_token" not in body:
        sys.exit(f"FortiFlex login failed (HTTP {status}): {json.dumps(body)[:300]}")
    return body["access_token"]


def flex(call, sn, access):
    return post_json(f"{API}/{call}", {"serialNumber": sn}, {"Authorization": f"Bearer {access}"})


def regenerate(sn, access):
    """POST entitlements/vm/token generates a fresh token and invalidates the previous one. A STOPPED entitlement is
    reactivated first. Like the autoscale Lambda, HTTP 200 with status 0 is success, and HTTP 400 with status -1 means
    the entitlement is PENDING and cannot be changed, which is fine."""
    status, body = flex("reactivate", sn, access)
    ok = (status == 200 and body.get("status") in (0, None)) or (status == 400 and body.get("status") == -1)
    if not ok:
        print(f"    reactivate: HTTP {status} {json.dumps(body)[:200]} (continuing)")
    status, body = flex("vm/token", sn, access)
    ents = body.get("entitlements") if isinstance(body, dict) else None
    if status != 200 or not ents or not ents[0].get("token"):
        raise RuntimeError(f"HTTP {status} {json.dumps(body)[:300]}")
    return ents[0]


# ---- main ---------------------------------------------------------------------------------------------------------

def load_serials(path):
    if not os.path.exists(path):
        sys.exit(f"{path} not found.\nCopy {os.path.join(HERE, 'fortiflex_serials.json.example')} to that name and fill in the six "
                 f"entitlement serial numbers.")
    with open(path) as f:
        data = json.load(f)
    missing = [u for u in UNITS if not data.get(u) or "XXXX" in str(data.get(u))]
    if missing:
        sys.exit(f"{path} has no serial number for: {', '.join(missing)}")
    return {u: data[u] for u in UNITS}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", nargs="?", default="refresh", choices=["refresh", "stop"])
    ap.add_argument("--tfvars", default=os.path.join(ROOT, "terraform", "terraform.tfvars"), help="file to update")
    ap.add_argument("--serials", default=os.path.join(HERE, "fortiflex_serials.json"), help="entitlement serial numbers")
    ap.add_argument("--only", nargs="+", choices=list(UNITS), help="regenerate only these units")
    ap.add_argument("--dry-run", action="store_true", help="show the plan; no API calls and no changes")
    ap.add_argument("--show", action="store_true", help="print the full tokens (default shows the last four characters)")
    args = ap.parse_args()

    serials = load_serials(args.serials)
    units = [u for u in UNITS if not args.only or u in args.only]
    if not os.path.exists(args.tfvars):
        sys.exit(f"{args.tfvars} not found")
    with open(args.tfvars) as f:
        text = f.read()

    if args.command == "stop":
        print(f"{'DRY RUN: ' if args.dry_run else ''}stop {len(units)} entitlements")
        for u in units:
            print(f"  {u:17} {serials[u]}")
        if args.dry_run:
            return
        user, pw = credentials()
        access = login(user, pw)
        bad = []
        for u in units:
            status, body = flex("stop", serials[u], access)
            print(f"  stop {u}: HTTP {status}")
            if status != 200:
                bad.append(u)
        if bad:
            sys.exit("not stopped: " + ", ".join(bad))
        return

    # check every target line first: regenerating a token invalidates the old one, so never start without a place to save it
    print(f"{'DRY RUN' if args.dry_run else 'regenerate'}: {args.tfvars}")
    problems = []
    for u in units:
        span = find_setting(text, u)
        current = text[span[0]:span[1]] if span else None
        block, setting = UNITS[u]
        where = f"{block}.{setting}" if block else setting
        print(f"  {u:17} {serials[u]:18} {where:38} current {mask(current)}" if span else
              f"  {u:17} {serials[u]:18} {where:38} NOT FOUND")
        if not span:
            problems.append(where)
    if problems:
        sys.exit("\nthese settings must exist as active lines (not commented out) in the tfvars file first:\n  " + "\n  ".join(problems))
    if args.dry_run:
        return

    user, pw = credentials()
    access = login(user, pw)
    done, failed = [], []
    for u in units:
        try:
            ent = regenerate(serials[u], access)
        except Exception as e:
            print(f"  {u}: FAILED ({e})")
            failed.append(u)
            continue
        token = ent["token"]
        # save each token as soon as it exists: a later failure must not lose an earlier, already-regenerated one
        text = set_token(text, u, token)
        write_atomic(args.tfvars, text)
        print(f"  {u}: new token {token if args.show else mask(token)}  status={ent.get('status')} tokenStatus={ent.get('tokenStatus')}")
        done.append(u)

    print(f"\nupdated {len(done)} of {len(units)} tokens in {args.tfvars}")
    if failed:
        sys.exit("not regenerated: " + ", ".join(failed))


if __name__ == "__main__":
    main()
