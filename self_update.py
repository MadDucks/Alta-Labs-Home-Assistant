"""Gitea-backed self-update path.

The integration is hosted on a Gitea repo (default Robot_Devil/alta-control
on the house Gitea at 192.168.1.35:3000). This module wraps the bits we
need to:

  * list releases / tags
  * pull the source tree for a given tag
  * atomic-swap the on-disk integration directory

The user provides a Gitea PAT via the integration's options form
(ConfigEntry.options["gitea_token"]). The token only leaves HA to reach
the configured Gitea host.

Why not git's own protocol? HA's container filesystem is bind-mounted,
and the deployment prefers plain zipball downloads that do not require
a `git` binary in the container. The atomic-swap pattern is: download
to a temp dir, sync into a sibling dir, then `os.replace()`.
"""

from __future__ import annotations

import io
import json
import logging
import os
import shutil
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

_LOGGER = logging.getLogger(__name__)


class GiteaError(RuntimeError):
    """Raised on Gitea API or transport errors."""


class GiteaClient:
    """Thin wrapper around the Gitea REST API for releases + archive download."""

    def __init__(self, base_url: str, repo: str, token: str | None) -> None:
        # strip trailing slash so urljoin behaves
        self.base_url = base_url.rstrip("/")
        self.repo = repo
        self.token = token or ""

    def _request(self, path: str) -> bytes:
        url = f"{self.base_url}{path}"
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        if self.token:
            req.add_header("Authorization", f"token {self.token}")
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.read()
        except urllib.error.HTTPError as err:
            raise GiteaError(f"{url} returned {err.code}") from err
        except urllib.error.URLError as err:
            raise GiteaError(f"{url} unreachable: {err}") from err

    def latest_release(self) -> dict[str, Any]:
        """Latest published release (tag + tarball URL)."""
        body = self._request(f"/api/v1/repos/{self.repo}/releases?limit=1")
        try:
            rels = json.loads(body)
        except ValueError as err:
            raise GiteaError("gitea returned non-json release list") from err
        if not rels:
            raise GiteaError("no releases published")
        return rels[0]

    def latest_tag(self) -> str:
        """Latest semver tag, falling back to release tag_name."""
        try:
            rel = self.latest_release()
            return rel["tag_name"]
        except GiteaError:
            body = self._request(f"/api/v1/repos/{self.repo}/tags?limit=1")
            tags = json.loads(body)
            if not tags:
                raise GiteaError("no tags published") from None
            return tags[0]["name"]


def _download(url: str, dest: str) -> None:
    """Stream a tarball to disk."""
    req = urllib.request.Request(url)
    with urllib.request.urlopen(req, timeout=120) as resp, open(dest, "wb") as f:
        shutil.copyfileobj(resp, f)


def fetch_archive(base_url: str, repo: str, tag: str, dest: str, token: str | None) -> str:
    """Download the tagged source tarball to `dest`. Returns the tarball path."""
    # Gitea archives: /api/v1/repos/{owner}/{repo}/archive/{tag}.tar.gz
    safe_tag = urllib.parse.quote(tag, safe="")
    url = f"{base_url.rstrip('/')}/api/v1/repos/{repo}/archive/{safe_tag}.tar.gz"
    _download(url, dest)
    return dest


def extract_overlay(archive_path: str, stage_dir: str) -> str:
    """Extract the tarball into stage_dir.

    Gitea archives nest the files in a single top-level directory
    (e.g. alta-control-1.2.3/custom_components/...). We strip that
    prefix so the tree that lands on disk is what HA expects to import.
    """
    os.makedirs(stage_dir, exist_ok=True)
    with tarfile.open(archive_path, "r:gz") as tf:
        for member in tf.getmembers():
            if member.name.startswith("__pycache__/") or member.name.endswith("/__pycache__"):
                continue
            if ".pyc" in member.name or member.name.endswith(".pyc"):
                continue
            # strip the top-level dir
            parts = member.name.split("/", 1)
            if len(parts) < 2:
                continue
            member.name = parts[1]
            if not member.name:
                continue
            tf.extract(member, stage_dir)
    return stage_dir


def atomic_swap(src_dir: str, dest_dir: str) -> None:
    """Replace dest_dir's contents with src_dir's contents atomically.

    The HA container holds /config on a bind-mount, so os.replace
    across mount points fails. We use a 2-step swap:
      1. move dest_dir to dest_dir + ".old.{ts}"
      2. move src_dir to dest_dir
      3. remove the .old dir

    If step 2 fails we restore the .old dir.
    """
    parent = os.path.dirname(os.path.abspath(dest_dir))
    backup = os.path.join(parent, f".{os.path.basename(dest_dir)}.old.{int(time.time())}")
    if os.path.exists(dest_dir):
        os.rename(dest_dir, backup)
    try:
        os.rename(src_dir, dest_dir)
    except Exception:
        # restore from backup
        if os.path.exists(backup):
            os.rename(backup, dest_dir)
        raise
    else:
        shutil.rmtree(backup, ignore_errors=True)


def install_tag(base_url: str, repo: str, tag: str, integration_dir: str, token: str | None) -> str:
    """Download a tagged release and atomically swap it into the running integration dir.

    Returns the tag that was installed. Caller is expected to restart HA
    afterwards; we don't restart for them.
    """
    with tempfile.TemporaryDirectory(prefix="alta_upd_") as tmp:
        archive = os.path.join(tmp, "src.tar.gz")
        stage = os.path.join(tmp, "stage")
        fetch_archive(base_url, repo, tag, archive, token)
        extract_overlay(archive, stage)
        # the archive contents land at stage/custom_components/alta_control/
        # HA expects the integration to live at <config>/custom_components/alta_control
        # so the dest_dir is the integration directory itself.
        atomic_swap(stage, integration_dir)
    return tag
