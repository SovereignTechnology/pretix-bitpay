"""Unpack a few folders of a public Docker image, pinned by digest, without Docker: REPO DIGEST DIR FOLDER..."""
import hashlib
import json
import pathlib
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

repo, digest, dest, *folders = sys.argv[1:]
dest = pathlib.Path(dest)
dest.mkdir(parents=True)


def curl(url, *headers):
    # -L with curl, not urllib: it does not hand the token on to the storage host. The headers go in on
    # stdin, so that no error message repeats them.
    r = subprocess.run(["curl", "-fsSL", "--retry", "3", "-H", "@-", url], input="\n".join(headers).encode(), capture_output=True)
    if r.returncode:
        sys.exit(f"{url}: {r.stderr.decode()[-200:]}")
    return r.stdout


def blob(d, kind="blobs", *headers):
    data = curl(f"https://registry-1.docker.io/v2/{repo}/{kind}/{d}", f"Authorization: Bearer {token}", *headers)
    assert "sha256:" + hashlib.sha256(data).hexdigest() == d, f"{d} is not what came"
    return data


token = json.loads(curl(f"https://auth.docker.io/token?service=registry.docker.io&scope=repository:{repo}:pull"))["token"]
accept = "Accept: application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json"
layers = [layer["digest"] for layer in json.loads(blob(digest, "manifests", accept))["layers"]]
with ThreadPoolExecutor(4) as pool:
    for data in pool.map(blob, layers):     # in order: a later layer replaces files of an earlier one
        # exit 2: this layer has none of the folders
        r = subprocess.run(["tar", "-xz", "--no-same-owner", "-C", dest, "--wildcards", *[f + "/*" for f in folders]], input=data, capture_output=True)
        assert r.returncode in (0, 2), r.stderr[-300:]
print(repo, sorted(p.name for p in dest.iterdir()))
