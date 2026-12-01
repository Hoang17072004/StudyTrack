from urllib.parse import urlparse


GRAPH_SCOPES = ["User.Read", "User.ReadBasic.All"]
GRAPH_USERS_URL = "https://graph.microsoft.com/v1.0/users"


class DirectorySyncError(ValueError):
    """Raised when Microsoft Graph returns unusable directory data."""


def parse_users_page(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("value"), list):
        raise DirectorySyncError("Microsoft Graph returned an invalid users page.")

    users = []
    for item in payload["value"]:
        if not isinstance(item, dict):
            raise DirectorySyncError("Microsoft Graph returned an invalid user entry.")

        oid = item.get("id")
        upn = item.get("userPrincipalName")
        display_name = item.get("displayName")
        email = item.get("mail")
        if not isinstance(oid, str) or not oid:
            raise DirectorySyncError("A directory user is missing its object ID.")
        if not isinstance(upn, str) or not upn:
            raise DirectorySyncError("A directory user is missing its sign-in name.")
        if display_name is not None and not isinstance(display_name, str):
            raise DirectorySyncError("A directory user has an invalid display name.")
        if email is not None and not isinstance(email, str):
            raise DirectorySyncError("A directory user has an invalid email address.")

        users.append(
            {
                "oid": oid,
                "email": (email or upn)[:255],
                "display_name": (display_name or upn)[:255],
            }
        )

    next_link = payload.get("@odata.nextLink")
    if next_link is not None:
        if not isinstance(next_link, str):
            raise DirectorySyncError("Microsoft Graph returned an invalid page link.")
        parsed = urlparse(next_link)
        if (
            parsed.scheme != "https"
            or parsed.hostname != "graph.microsoft.com"
            or parsed.port not in (None, 443)
            or parsed.path != "/v1.0/users"
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise DirectorySyncError("Microsoft Graph returned an unsafe page link.")

    return users, next_link
