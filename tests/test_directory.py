import unittest

from directory import DirectorySyncError, parse_users_page


class DirectoryPageTests(unittest.TestCase):
    def test_normalizes_user_rows_and_uses_upn_when_mail_is_empty(self):
        users, next_link = parse_users_page(
            {
                "value": [
                    {
                        "id": "object-1",
                        "displayName": "An Nguyen",
                        "userPrincipalName": "an@example.com",
                        "mail": None,
                    }
                ]
            }
        )

        self.assertIsNone(next_link)
        self.assertEqual(
            users,
            [
                {
                    "oid": "object-1",
                    "email": "an@example.com",
                    "display_name": "An Nguyen",
                }
            ],
        )

    def test_rejects_pagination_links_outside_microsoft_graph(self):
        with self.assertRaises(DirectorySyncError):
            parse_users_page(
                {
                    "value": [],
                    "@odata.nextLink": "https://attacker.example/v1.0/users?page=2",
                }
            )

    def test_requires_stable_directory_identity(self):
        with self.assertRaises(DirectorySyncError):
            parse_users_page({"value": [{"displayName": "No ID"}]})


if __name__ == "__main__":
    unittest.main()
