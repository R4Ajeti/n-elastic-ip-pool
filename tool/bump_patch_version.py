"""Prepare the next patch version when a push did not already change it.

Prints the new version when files were updated and nothing when no bump is
needed. Uses the standard library only, so CI can run it without an install.
"""

import argparse
import re
import subprocess
import sys
import tomllib
from pathlib import Path

MANIFEST_FILE_NAME_STR = "pyproject.toml"
README_FILE_NAME_STR = "README.md"
PARENT_REVISION_STR = "HEAD^"
STABLE_VERSION_PATTERN_STR = r"(\d+)\.(\d+)\.(\d+)"
MANIFEST_VERSION_PATTERN_STR = r'(?ms)(^\[project\]$.*?^version = ")[^"]+(")'
README_VERSION_PATTERN_STR = r"(\(version `)[^`]+(`\))"


class VersionBumpError(Exception):
    """The version needs a person to decide."""


def parseStableVersion(versionStr: str) -> tuple[int, int, int] | None:
    match = re.fullmatch(STABLE_VERSION_PATTERN_STR, versionStr)
    return tuple(int(part) for part in match.groups()) if match else None


def readManifestVersion(manifestStr: str) -> str:
    return tomllib.loads(manifestStr)["project"]["version"]


def readVersionAtRevision(repositoryPath: Path, revisionStr: str) -> str | None:
    """Return the version at a revision, or None when it cannot be read."""
    result = subprocess.run(
        ["git", "show", f"{revisionStr}:{MANIFEST_FILE_NAME_STR}"],
        cwd=repositoryPath,
        capture_output=True,
        encoding="utf-8",
    )
    return readManifestVersion(result.stdout) if result.returncode == 0 else None


def chooseTargetVersion(currentVersionStr: str, baseVersionStr: str | None) -> str | None:
    """Return the next patch version, or None when the current one should stay."""
    if baseVersionStr is None:
        return None

    currentVersion = parseStableVersion(currentVersionStr)
    if currentVersionStr != baseVersionStr:
        baseVersion = parseStableVersion(baseVersionStr)
        if currentVersion and baseVersion and currentVersion < baseVersion:
            raise VersionBumpError(
                f"Version went back from {baseVersionStr} to {currentVersionStr}. "
                f"Set a version above {baseVersionStr} by hand."
            )
        return None

    if currentVersion is None:
        raise VersionBumpError(
            f"{currentVersionStr} is not MAJOR.MINOR.PATCH. Set the next version by hand."
        )
    major, minor, patch = currentVersion
    return f"{major}.{minor}.{patch + 1}"


def replaceVersion(contentStr: str, patternStr: str, targetVersionStr: str, fileNameStr: str) -> str:
    updatedStr, countInt = re.subn(patternStr, rf"\g<1>{targetVersionStr}\g<2>", contentStr)
    if countInt != 1:
        raise VersionBumpError(f"Expected one version in {fileNameStr}, found {countInt}.")
    return updatedStr


def bumpPatchVersion(repositoryPath: Path, baseRevisionStr: str) -> str | None:
    """Update every version location and return the new version, if one is needed."""
    manifestPath = repositoryPath / MANIFEST_FILE_NAME_STR
    readmePath = repositoryPath / README_FILE_NAME_STR
    manifestStr = manifestPath.read_text(encoding="utf-8")

    # A new branch or a force push leaves no usable base, so use the parent commit.
    baseVersionStr = readVersionAtRevision(
        repositoryPath, baseRevisionStr
    ) or readVersionAtRevision(repositoryPath, PARENT_REVISION_STR)
    targetVersionStr = chooseTargetVersion(readManifestVersion(manifestStr), baseVersionStr)
    if targetVersionStr is None:
        return None

    updatedManifestStr = replaceVersion(
        manifestStr, MANIFEST_VERSION_PATTERN_STR, targetVersionStr, MANIFEST_FILE_NAME_STR
    )
    if readManifestVersion(updatedManifestStr) != targetVersionStr:
        raise VersionBumpError(f"Could not update [project].version in {MANIFEST_FILE_NAME_STR}.")
    updatedReadmeStr = replaceVersion(
        readmePath.read_text(encoding="utf-8"),
        README_VERSION_PATTERN_STR,
        targetVersionStr,
        README_FILE_NAME_STR,
    )

    # Write only after both replacements succeed, so a failure changes nothing.
    manifestPath.write_text(updatedManifestStr, encoding="utf-8")
    readmePath.write_text(updatedReadmeStr, encoding="utf-8")
    return targetVersionStr


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base-revision",
        default="origin/main",
        help="revision main pointed at before the push (default: %(default)s)",
    )
    argument = parser.parse_args()
    try:
        versionStr = bumpPatchVersion(Path.cwd(), argument.base_revision)
    except VersionBumpError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    if versionStr is None:
        print("No bump needed.", file=sys.stderr)
    else:
        print(versionStr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
