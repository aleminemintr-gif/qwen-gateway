import os
import tempfile
import unittest

from gateway.store import Store, hash_key, new_key


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.store = Store(os.path.join(self.dir, "gateway.db"))

    def tearDown(self):
        self.store.close()

    def test_a_created_key_authenticates_and_is_not_stored_in_the_clear(self):
        key = self.store.create_user("amin")
        self.assertTrue(key.startswith("sk-"))
        user = self.store.user_by_key(key)
        self.assertEqual(user["name"], "amin")
        self.assertNotEqual(user["key_hash"], key)
        self.assertEqual(user["key_hash"], hash_key(key))
        self.assertEqual(self.store.user_by_key("sk-wrong"), None)

    def test_duplicate_names_are_refused_by_the_database(self):
        self.store.create_user("amin")
        with self.assertRaises(Exception):
            self.store.create_user("amin")

    def test_disable_and_enable(self):
        self.store.create_user("amin")
        self.assertTrue(self.store.set_disabled("amin", True))
        self.assertEqual(self.store.user_by_name("amin")["disabled"], 1)
        self.assertTrue(self.store.set_disabled("amin", False))
        self.assertEqual(self.store.user_by_name("amin")["disabled"], 0)
        self.assertFalse(self.store.set_disabled("nobody", True))

    def test_rotate_invalidates_the_old_key(self):
        old = self.store.create_user("amin")
        new = self.store.rotate_key("amin")
        self.assertIsNone(self.store.user_by_key(old))
        self.assertEqual(self.store.user_by_key(new)["name"], "amin")
        self.assertIsNone(self.store.rotate_key("nobody"))

    def test_usage_today_sums_requests_and_tokens(self):
        key = self.store.create_user("amin")
        user = self.store.user_by_key(key)
        self.store.record_usage(user["id"], "qwen", 10, 20, "ok", "primary")
        self.store.record_usage(user["id"], "qwen", 1, 2, "ok_stream", "primary")
        usage = self.store.usage_today(user["id"], "1970-01-01T00:00:00+00:00")
        self.assertEqual(usage, {"requests": 2, "tokens": 33})
        future = self.store.usage_today(user["id"], "2999-01-01T00:00:00+00:00")
        self.assertEqual(future, {"requests": 0, "tokens": 0})

    def test_usage_summary_lists_every_user(self):
        a = self.store.create_user("a")
        self.store.create_user("b")
        user = self.store.user_by_key(a)
        self.store.record_usage(user["id"], "m", 1, 1, "ok")
        summary = {row["name"]: row for row in self.store.usage_summary("1970-01-01T00:00:00+00:00")}
        self.assertEqual(summary["a"]["requests"], 1)
        self.assertEqual(summary["b"]["requests"], 0)

    def test_memory_add_list_delete(self):
        key = self.store.create_user("amin")
        user = self.store.user_by_key(key)
        first = self.store.add_memory(user["id"], "likes tea")
        self.store.add_memory(user["id"], "lives in Amsterdam")
        facts = self.store.list_memory(user["id"])
        self.assertEqual(len(facts), 2)
        self.assertTrue(self.store.delete_memory(user["id"], first))
        self.assertFalse(self.store.delete_memory(user["id"], 9999))
        self.assertEqual(len(self.store.list_memory(user["id"])), 1)
        self.assertEqual(self.store.clear_memory(user["id"]), 1)
        self.assertEqual(self.store.list_memory(user["id"]), [])

    def test_state_survives_a_reopen(self):
        key = self.store.create_user("amin")
        self.store.close()
        reopened = Store(os.path.join(self.dir, "gateway.db"))
        self.assertEqual(reopened.user_by_key(key)["name"], "amin")
        reopened.close()
