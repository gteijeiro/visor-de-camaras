import json
import unittest
from unittest.mock import patch

from imou_cloud import CloudError, ImouCloud, signature


class CloudTest(unittest.TestCase):
    def client(self, expired=False):
        saved = []
        return ImouCloud(
            "or",
            "demo_project",
            "test_secret",
            "refresh",
            "Ot_example",
            0 if expired else 4102444800,
            saved.append,
        ), saved

    def test_signature_fixture_from_imou_documentation(self):
        self.assertEqual(
            signature(
                "test123456789test123456789", 1706511734, "f5a1ae2d-c09c-4d39-a744-83a5c2c653c2"
            ),
            "xjhCQBoJ9hRDsCjyDcHjtDNzRZ3ZJezcawsfWeiaoxU=",
        )

    @patch("imou_cloud._post")
    def test_refresh_then_secondary_live_stream(self, send):
        client, saved = self.client(expired=True)
        send.side_effect = [
            {"access_token": "Ot_mock", "refresh_token": "new", "expires_in": 7200},
            {"result": {"code": "0", "data": {"url": "rtsp://example.invalid/cam"}}},
        ]
        self.assertEqual(client.stream_url("Demo", 0, 1), "rtsp://example.invalid/cam")
        first, second = (item.args[0] for item in send.call_args_list)
        self.assertEqual(first.full_url, "https://openapi-or.easy4ip.com/openapi/oauthTokenV2")
        self.assertIn(b"grant_type=refresh_token", first.data)
        self.assertEqual(
            json.loads(second.data)["params"],
            {"deviceId": "Demo", "channelId": 0, "streamId": 1, "token": "Ot_mock"},
        )
        self.assertEqual(saved[-1]["refresh"], "new")

    @patch("imou_cloud._post")
    def test_device_inventory_is_projected(self, send):
        client, _ = self.client()
        send.return_value = {
            "result": {
                "code": "0",
                "data": {
                    "deviceList": [
                        {
                            "deviceId": "Demo",
                            "deviceName": "Entrada",
                            "devicePasswordV2": "EXCLUDE",
                            "channelList": [{"channelId": "0"}],
                        }
                    ]
                },
            }
        }
        self.assertEqual(
            client.devices(), [{"device_id": "Demo", "channel": 0, "name": "Entrada", "model": ""}]
        )

    @patch("imou_cloud._post")
    def test_event_fields_and_pagination(self, send):
        client, _ = self.client()
        send.return_value = {
            "result": {
                "code": "0",
                "data": {
                    "messages": [
                        {
                            "localTime": "20261211T100000",
                            "msgType": "detection.motion.detected",
                            "token": "EXCLUDE",
                        }
                    ],
                    "nextAlarmId": "50",
                },
            }
        }
        expected = [{"time": "20261211T100000", "type": "detection.motion.detected"}]
        self.assertEqual(client.events("Demo", 0, "2026-12-11"), {"events": expected, "next": "50"})
        self.assertEqual(client.events("Demo", 0, "2026-12-11", "50")["next"], None)
        self.assertEqual(
            json.loads(send.call_args.args[0].data)["params"]["beginTime"], "20261211T000000"
        )

    @patch("imou_cloud._post")
    def test_expired_token_retried_once_and_error_redacted(self, send):
        client, _ = self.client()
        send.side_effect = [
            {"result": {"code": "TK1002"}},
            {"access_token": "Ot_new", "refresh_token": "r", "expires_in": 7200},
            {"result": {"code": "OP1009", "msg": "PRIVATE"}},
        ]
        with self.assertRaises(CloudError) as err:
            client.stream_url("Demo")
        self.assertNotIn("PRIVATE", str(err.exception))
        self.assertIn("OP1009", str(err.exception))
        self.assertEqual(send.call_count, 3)

    @patch("imou_cloud._post")
    def test_local_files_not_accepted_as_media_urls(self, send):
        client, _ = self.client()
        send.return_value = {"result": {"code": "0", "data": {"url": "file:///etc/passwd"}}}
        with self.assertRaises(CloudError):
            client.stream_url("Demo")

    def test_region_is_not_user_supplied_hostname(self):
        with self.assertRaises(CloudError):
            ImouCloud("or.bad.invalid/", "a", "b")


if __name__ == "__main__":
    unittest.main()
