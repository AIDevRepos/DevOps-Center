import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from check_ci_artifacts import workflow_file, references_artifacts

class CiArtifactsTests(unittest.TestCase):
    def test_workflow_and_action_locations(self):
        self.assertTrue(workflow_file('.github/workflows/ci.yml'))
        self.assertTrue(workflow_file('tools/local/action.yaml'))
        self.assertFalse(workflow_file('docs/action-notes.md'))
    def test_artifact_references_and_release_distinction(self):
        self.assertTrue(references_artifacts('- uses: actions/upload-artifact@v4'))
        self.assertTrue(references_artifacts('- uses: actions/download-artifact@v4'))
        self.assertTrue(references_artifacts('- uses: actions/upload-pages-artifact@v3'))
        self.assertTrue(references_artifacts('- uses: actions/deploy-pages@v4'))
        self.assertTrue(references_artifacts('require("@actions/artifact")'))
        self.assertFalse(references_artifacts('# uses: actions/upload-artifact@v4'))
        self.assertFalse(references_artifacts('- uses: softprops/action-gh-release@v3'))
