import io
import json
import ssl
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

from core.common import LabError
from core.config import get_tushare_token, https_context
from core.prepare_data import tushare_http


class ProjectConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.parent = Path(self.temp.name)
        self.root = self.parent / "independent-project"
        (self.root / "config").mkdir(parents=True)
        self.path = self.root / "config/tushare.local.json"

    def tearDown(self):
        self.temp.cleanup()

    def test_project_config_has_priority_over_inherited_environment(self):
        self.path.write_text(json.dumps({"token": "project-token"}))
        with patch.dict("os.environ", {"TUSHARE_TOKEN": "shared-token"}):
            self.assertEqual(get_tushare_token(self.root), "project-token")

    def test_parent_environment_file_is_never_read(self):
        (self.parent / ".env").write_text("TUSHARE_TOKEN=old-project-token\n")
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaisesRegex(LabError, "不读取父目录"):
                get_tushare_token(self.root)
        with patch.dict("os.environ", {"TUSHARE_TOKEN": "explicit-env-token"}):
            self.assertEqual(get_tushare_token(self.root), "explicit-env-token")

    def test_invalid_local_config_does_not_fall_back_or_leak_values(self):
        for content in ('{"token":"sensitive-value"', '{"token":""}', '{"token":null}', '{"token":"sensitive-value","extra":1}'):
            self.path.write_text(content)
            with self.subTest(content=content), patch.dict("os.environ", {"TUSHARE_TOKEN": "shared-token"}):
                with self.assertRaises(LabError) as caught:
                    get_tushare_token(self.root)
                self.assertNotIn("sensitive-value", str(caught.exception))
                self.assertNotIn("shared-token", str(caught.exception))

    def test_http_request_uses_this_project_configuration(self):
        self.path.write_text(json.dumps({"token": "project-test-token"}))
        reply = {"code": 0, "data": {"fields": ["ts_code"], "items": [["000001.SZ"]]}}
        with patch("core.config.PROJECT_ROOT", self.root), patch.dict("os.environ", {"TUSHARE_TOKEN": "shared-token"}), patch("core.prepare_data.urlopen", return_value=io.BytesIO(json.dumps(reply).encode())) as http:
            rows = tushare_http("daily", {"ts_code": "000001.SZ"}, ["ts_code"])
        self.assertEqual(rows, [{"ts_code": "000001.SZ"}])
        self.assertEqual(json.loads(http.call_args.args[0].data)["token"], "project-test-token")


    def test_empty_mac_python_ca_store_uses_system_roots_without_global_changes(self):
        context = Mock()
        context.cert_store_stats.return_value = {"x509_ca": 0}
        with patch("core.config.ssl.create_default_context", return_value=context), patch("core.config.sys.platform", "darwin"), patch("core.config.Path.is_file", return_value=True), patch.dict("os.environ", {}, clear=True):
            self.assertIs(https_context(), context)
            context.load_verify_locations.assert_called_once_with(cafile="/etc/ssl/cert.pem")
            context.reset_mock()
            with patch.dict("os.environ", {"SSL_CERT_FILE": "/explicit/ca.pem"}):
                https_context()
            context.load_verify_locations.assert_not_called()
            context.cert_store_stats.return_value = {"x509_ca": 10}
            https_context()
            context.load_verify_locations.assert_not_called()

    def test_https_certificate_and_hostname_checks_stay_enabled(self):
        context = https_context()
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)


if __name__ == "__main__":
    unittest.main()
