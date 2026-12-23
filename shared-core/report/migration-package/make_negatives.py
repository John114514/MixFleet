"""Build adversarial migration packages from a valid export (issue #13 evidence).

Usage: python make_negatives.py <valid_package.zip> <out_dir>
Each produced *.zip has a matching expectation in EXPECTATIONS (see bottom).
"""
import hashlib
import io
import json
import os
import sys
import zipfile

VALID = sys.argv[1]
OUT = sys.argv[2]
os.makedirs(OUT, exist_ok=True)

with zipfile.ZipFile(VALID) as z:
    manifest = json.loads(z.read("manifest.json"))
    files = {i.filename: z.read(i.filename) for i in z.infolist()}


def rebuild(name, entries, manifest_doc, extra_raw=None):
    """entries: ordered list of (path, bytes, compress_type); manifest_doc written first."""
    path = os.path.join(OUT, name)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("manifest.json", json.dumps(manifest_doc, ensure_ascii=False, indent=2).encode(), zipfile.ZIP_DEFLATED)
        for p, data, ct in entries:
            z.writestr(p, data, ct)
        for p, data in (extra_raw or []):
            z.writestr(p, data, zipfile.ZIP_DEFLATED)
    return path


def with_manifest_entry(mdoc, path, data, kind="other", listed=True):
    if listed:
        mdoc["entries"].append({
            "path": path, "kind": kind, "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        })
        mdoc["totals"] = {"entries": len(mdoc["entries"]), "bytes": sum(e["size"] for e in mdoc["entries"])}
    return mdoc


# 1) tampered media: flip one byte inside the stored mp4 (size unchanged) -> package_corrupted
base_entries = [(p, files[p], zipfile.ZIP_STORED if p.startswith("output/") else zipfile.ZIP_DEFLATED)
                for p in ("data/state.json", "data/settings.json", "data/task-log.v1.jsonl", "output/mix_0001/slice_001.mp4")]
tampered = list(base_entries)
media = bytearray(files["output/mix_0001/slice_001.mp4"])
media[len(media) // 2] ^= 0xFF
tampered[-1] = ("output/mix_0001/slice_001.mp4", bytes(media), zipfile.ZIP_STORED)
rebuild("tampered-media.zip", tampered, manifest)

# 2) forbidden path declared in manifest -> package_forbidden_entry
m = json.loads(json.dumps(manifest))
cookie_path = "cookies/network/cookies.sqlite"
cookie_bytes = b"SQLite format 3\x00fake-cookie-db"
m = with_manifest_entry(m, cookie_path, cookie_bytes)
rebuild("cookies-entry.zip", base_entries + [(cookie_path, cookie_bytes, zipfile.ZIP_DEFLATED)], m)

# 3) forbidden path present in zip but undeclared -> package_forbidden_entry
rebuild("cookies-undeclared.zip", base_entries, manifest, extra_raw=[("cookies/evil.sqlite", cookie_bytes)])

# 4) undeclared non-forbidden extra entry -> package_unexpected_entry
rebuild("extra-entry.zip", base_entries, manifest, extra_raw=[("data/extra.txt", b"hello")])

# 5) smuggled cookies in settings.json (valid manifest / sha / totals) -> package_forbidden_content
m = json.loads(json.dumps(manifest))
settings = json.loads(files["data/settings.json"])
settings["sau_cookies_dir"] = "C:/Users/demo/.mixfleet/cookies"
settings_bytes = json.dumps(settings, ensure_ascii=False, indent=2).encode()
entries5 = list(base_entries)
entries5[1] = ("data/settings.json", settings_bytes, zipfile.ZIP_DEFLATED)
for e in m["entries"]:
    if e["path"] == "data/settings.json":
        e["size"] = len(settings_bytes)
        e["sha256"] = hashlib.sha256(settings_bytes).hexdigest()
m["totals"] = {"entries": len(m["entries"]), "bytes": sum(e["size"] for e in m["entries"])}
rebuild("smuggled-settings-cookie.zip", entries5, m)

# 6) smuggled cookies in state.json (login map + cookie field) -> package_forbidden_content
m = json.loads(json.dumps(manifest))
state = json.loads(files["data/state.json"])
state["login"] = {"acc_0001": {"cookie_file": "cookies/acc_0001.txt", "qr_path": "qr.png"}}
state["accounts"][0]["sessionid"] = "deadbeef"
state_bytes = json.dumps(state, ensure_ascii=False, separators=(",", ":")).encode()
entries6 = list(base_entries)
entries6[0] = ("data/state.json", state_bytes, zipfile.ZIP_DEFLATED)
for e in m["entries"]:
    if e["path"] == "data/state.json":
        e["size"] = len(state_bytes)
        e["sha256"] = hashlib.sha256(state_bytes).hexdigest()
m["totals"] = {"entries": len(m["entries"]), "bytes": sum(e["size"] for e in m["entries"])}
rebuild("smuggled-state-login.zip", entries6, m)

# 7) Netscape cookie line smuggled into an "other"/task_log style text entry -> package_forbidden_content
m = json.loads(json.dumps(manifest))
netscape = b"# Netscape HTTP Cookie File\n.douyin.com\tTRUE\t/\tTRUE\t0\tsessionid\tSECRETSESSION\n"
p7 = "data/notes.txt"
m = with_manifest_entry(m, p7, netscape)
rebuild("smuggled-netscape-cookie.zip", base_entries + [(p7, netscape, zipfile.ZIP_DEFLATED)], m)

# 8) schema_version 2 -> package_schema_too_new
m = json.loads(json.dumps(manifest))
m["schema_version"] = 2
rebuild("schema-v2.zip", base_entries, m)

# 9) manifest version 2 -> package_version_too_new
m = json.loads(json.dumps(manifest))
m["version"] = 2
rebuild("manifest-version-2.zip", base_entries, m)

# 10) manifest with extra field -> package_manifest_invalid
m = json.loads(json.dumps(manifest))
m["extra_field"] = "nope"
rebuild("manifest-extra-field.zip", base_entries, m)

# 11) manifest totals mismatch -> package_manifest_invalid
m = json.loads(json.dumps(manifest))
m["totals"]["bytes"] += 1
rebuild("manifest-bad-totals.zip", base_entries, m)

# 12) truncated zip (cut the last 200 bytes) -> package_invalid_zip
raw = open(VALID, "rb").read()
open(os.path.join(OUT, "truncated.zip"), "wb").write(raw[:-200])

# 13) not a zip at all -> package_invalid_zip
open(os.path.join(OUT, "not-a-zip.zip"), "wb").write(b"this is definitely not a zip archive")

# 14) valid zip missing manifest.json -> package_manifest_missing
with zipfile.ZipFile(os.path.join(OUT, "missing-manifest.zip"), "w") as z:
    for p, data, ct in base_entries:
        z.writestr(p, data, ct)

EXPECTATIONS = {
    "tampered-media.zip": "package_corrupted",
    "cookies-entry.zip": "package_forbidden_entry",
    "cookies-undeclared.zip": "package_forbidden_entry",
    "extra-entry.zip": "package_unexpected_entry",
    "smuggled-settings-cookie.zip": "package_forbidden_content",
    "smuggled-state-login.zip": "package_forbidden_content",
    "smuggled-netscape-cookie.zip": "package_forbidden_content",
    "schema-v2.zip": "package_schema_too_new",
    "manifest-version-2.zip": "package_version_too_new",
    "manifest-extra-field.zip": "package_manifest_invalid",
    "manifest-bad-totals.zip": "package_manifest_invalid",
    "truncated.zip": "package_invalid_zip",
    "not-a-zip.zip": "package_invalid_zip",
    "missing-manifest.zip": "package_manifest_missing",
}
json.dump(EXPECTATIONS, open(os.path.join(OUT, "expectations.json"), "w"), indent=2)
print("wrote", len(EXPECTATIONS), "packages to", OUT)