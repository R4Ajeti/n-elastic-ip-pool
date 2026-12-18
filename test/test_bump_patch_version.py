import subprocess
import tempfile
import unittest
from pathlib import Path

from tool.bump_patch_version import VersionBumpError, bumpPatchVersion, readManifestVersion

MISSING_REVISION_STR = "0" * 40


class BumpPatchVersionTest(unittest.TestCase):
    def setUp(self) -> None:
        temporaryDirectory = tempfile.TemporaryDirectory()
        self.addCleanup(temporaryDirectory.cleanup)
        self.repositoryPath = Path(temporaryDirectory.name)
        self.runGit("init", "--quiet")
        self.baseRevisionStr = self.commitVersion("1.0.9")

    def runGit(self, *argument: str) -> str:
        result = subprocess.run(
            [
                "git",
                "-c", "user.name=test",
                "-c", "user.email=test@example.com",
                "-c", "commit.gpgsign=false",
                "-c", "core.hooksPath=/dev/null",
                *argument,
            ],
            cwd=self.repositoryPath,
            capture_output=True,
            check=True,
            encoding="utf-8",
        )
        return result.stdout.strip()

    def commitVersion(self, versionStr: str, readmeStr: str | None = None) -> str:
        (self.repositoryPath / "pyproject.toml").write_text(
            f'[build-system]\nrequires = []\n\n[project]\nname = "sample"\nversion = "{versionStr}"\n\n'
            '[tool.sample]\nversion = "7.7.7"\n',
            encoding="utf-8",
        )
        (self.repositoryPath / "README.md").write_text(
            readmeStr or f"`sample` (version `{versionStr}`) needs tool 1.0.9.\n",
            encoding="utf-8",
        )
        self.runGit("add", "--all")
        self.runGit("commit", "--quiet", "--allow-empty", "--message", versionStr)
        return self.runGit("rev-parse", "HEAD")

    def readFile(self, fileNameStr: str) -> str:
        return (self.repositoryPath / fileNameStr).read_text(encoding="utf-8")

    def testBumpsPatchInEveryLocation(self) -> None:
        self.commitVersion("1.0.9")

        self.assertEqual(bumpPatchVersion(self.repositoryPath, self.baseRevisionStr), "1.0.10")

        manifestStr = self.readFile("pyproject.toml")
        self.assertEqual(readManifestVersion(manifestStr), "1.0.10")
        self.assertIn('[tool.sample]\nversion = "7.7.7"', manifestStr)
        self.assertEqual(
            self.readFile("README.md"), "`sample` (version `1.0.10`) needs tool 1.0.9.\n"
        )

    def testRepeatedRunBumpsOnce(self) -> None:
        self.commitVersion("1.0.9")
        bumpPatchVersion(self.repositoryPath, self.baseRevisionStr)

        self.assertIsNone(bumpPatchVersion(self.repositoryPath, self.baseRevisionStr))
        self.assertEqual(readManifestVersion(self.readFile("pyproject.toml")), "1.0.10")

    def testKeepsVersionChangedByThePush(self) -> None:
        for versionStr in ("1.0.10", "1.1.0", "2.0.0rc1"):
            with self.subTest(version=versionStr):
                self.commitVersion(versionStr)

                self.assertIsNone(bumpPatchVersion(self.repositoryPath, self.baseRevisionStr))
                self.assertEqual(readManifestVersion(self.readFile("pyproject.toml")), versionStr)

    def testMissingBaseUsesParentCommit(self) -> None:
        self.commitVersion("1.0.10")
        self.assertIsNone(bumpPatchVersion(self.repositoryPath, MISSING_REVISION_STR))

        self.commitVersion("1.0.10")
        self.assertEqual(bumpPatchVersion(self.repositoryPath, MISSING_REVISION_STR), "1.0.11")

    def testFirstCommitKeepsItsVersion(self) -> None:
        self.assertIsNone(bumpPatchVersion(self.repositoryPath, MISSING_REVISION_STR))

    def testRejectsVersionThatWentBack(self) -> None:
        # 1.0.9 is above 1.0.10 as text, so this also checks numeric comparison.
        baseRevisionStr = self.commitVersion("1.0.10")
        self.commitVersion("1.0.9")

        with self.assertRaisesRegex(VersionBumpError, "went back from 1.0.10 to 1.0.9"):
            bumpPatchVersion(self.repositoryPath, baseRevisionStr)

    def testRejectsUnchangedPrerelease(self) -> None:
        baseRevisionStr = self.commitVersion("1.1.0rc1")
        self.commitVersion("1.1.0rc1")

        with self.assertRaisesRegex(VersionBumpError, "not MAJOR.MINOR.PATCH"):
            bumpPatchVersion(self.repositoryPath, baseRevisionStr)

    def testMissingReadmeVersionChangesNothing(self) -> None:
        self.commitVersion("1.0.9", readmeStr="No version here.\n")

        with self.assertRaisesRegex(VersionBumpError, "README.md, found 0"):
            bumpPatchVersion(self.repositoryPath, self.baseRevisionStr)
        self.assertEqual(readManifestVersion(self.readFile("pyproject.toml")), "1.0.9")


if __name__ == "__main__":
    unittest.main()
