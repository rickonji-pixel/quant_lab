from contextlib import chdir
import io
import json
import os
import ssl
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

from core.common import LabError
from core.config import get_tushare_token, https_context
from core.prepare_data import tushare_http


class ProjectConfigTests(unittest.TestCase):
    def test_files_cannot_supply_or_override_the_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "config/tushare.local.json").write_text('{"token":"ignored-file-value"}')
            (root / ".env").write_text("TUSHARE_TOKEN=ignored-env-file")
            with chdir(root), patch.dict(os.environ, {}, clear=True):
                with self.assertRaisesRegex(LabError, "TUSHARE_TOKEN"):
                    get_tushare_token()
                os.environ["TUSHARE_TOKEN"] = "   "
                with self.assertRaisesRegex(LabError, "TUSHARE_TOKEN"):
                    get_tushare_token()
                os.environ["TUSHARE_TOKEN"] = " example-test-value "
                self.assertEqual(get_tushare_token(), "example-test-value")

    def test_http_request_uses_environment(self):
        reply = {"code": 0, "data": {"fields": ["ts_code"], "items": [["000001.SZ"]]}}
        with patch.dict(os.environ, {"TUSHARE_TOKEN": "example-test-value"}), patch("core.prepare_data.urlopen", return_value=io.BytesIO(json.dumps(reply).encode())) as http:
            rows = tushare_http("daily", {"ts_code": "000001.SZ"}, ["ts_code"])
        self.assertEqual(rows, [{"ts_code": "000001.SZ"}])
        self.assertEqual(json.loads(http.call_args.args[0].data)["token"], "example-test-value")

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
