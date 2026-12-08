import json
import unittest
from unittest.mock import patch

from app import app


class VoteTests(unittest.TestCase):
    def test_get_and_vote(self):
        client = app.test_client()
        response = client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Cats", response.data)
        self.assertIsNotNone(client.get_cookie("voter_id"))
        with patch("app.Redis") as redis:
            self.assertEqual(client.post("/", data={"vote": "b"}).status_code, 200)
        queue, raw = redis.return_value.xadd.call_args.args
        self.assertEqual(queue, "votes-stream")
        self.assertEqual(json.loads(raw["payload"]), {"vote": "b", "voter_id": client.get_cookie("voter_id").value})


if __name__ == "__main__":
    unittest.main()
