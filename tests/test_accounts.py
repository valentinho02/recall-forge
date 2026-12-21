import os
import unittest
from unittest.mock import MagicMock, patch
from cryptography.fernet import Fernet
import accounts

class AccountsTest(unittest.TestCase):
    def test_password_hash_and_verification(self):
        p = "sample-password-123"
        h1 = accounts.hash_password(p); h2 = accounts.hash_password(p)
        self.assertNotEqual(h1,h2)
        self.assertNotIn(p,h1)
        self.assertTrue(accounts.verify_password(p,h1))
        self.assertFalse(accounts.verify_password("wrong",h1))
        self.assertFalse(accounts.verify_password(p,None))

    def test_keys_encrypted_and_bound_to_account(self):
        with patch.dict(os.environ, {"RECALLFORGE_MASTER_KEY": Fernet.generate_key().decode()}):
            key = "test-key-abcdefghijk"
            encrypted = accounts.encrypt_key("user1",key)
            self.assertNotIn(key,encrypted)
            self.assertEqual(accounts.decrypt_key("user1",encrypted),key)
            with self.assertRaises(RuntimeError):
                accounts.decrypt_key("user2",encrypted)

    def test_session_token_not_stored_plaintext(self):
        conn=MagicMock()
        account=accounts.Account("user1","web_user1",False)
        token=accounts.create_session(conn,account)
        self.assertEqual(len(token),43)
        args=conn.execute.call_args.args[1]
        self.assertEqual(args[0],accounts.token_hash(token))
        self.assertNotEqual(args[0],token)

    def test_registration_does_not_claim_cli_history(self):
        conn=MagicMock()
        account=accounts.create_account(conn,"inho","test-password-123")
        self.assertNotEqual(account.user_id,"inho")
        self.assertTrue(account.user_id.startswith("web_"))
        self.assertEqual(account.username,"inho")

if __name__ == "__main__":
    unittest.main()
