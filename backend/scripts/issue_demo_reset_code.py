"""Issue a private, one-time reset code for an existing Supabase Auth user."""

import argparse

from supabase import create_client

from app.config import settings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("email", help="Email of the demo Auth account")
    args = parser.parse_args()
    client = create_client(settings.supabase_url, settings.supabase_key)
    result = client.auth.admin.generate_link({"type": "recovery", "email": args.email.strip()})
    print(result.properties.email_otp)


if __name__ == "__main__":
    main()
