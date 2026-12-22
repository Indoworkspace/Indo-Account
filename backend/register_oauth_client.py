"""Register an app that may use "Sign in with Indo Account".

    cd backend
    python3 register_oauth_client.py --client-id eyebrowse --name "Eyebrowse" \
        --redirect-uri https://eyebrowse.example/callback --scopes profile,email

Run once per app. It writes one row to the personal table and prints nothing else.
"""
import argparse
import os
import sys

import boto3

sys.path.insert(0, ".")
from app.repository import DynamoAccountRepository  # noqa: E402

TABLE = os.getenv("PERSONAL_TABLE", "IndoAccountPersonal")
REGION = os.getenv("AWS_REGION", "ap-southeast-2")


def main() -> None:
    parser = argparse.ArgumentParser(description="Register an OAuth client.")
    parser.add_argument("--client-id", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--redirect-uri", required=True, action="append", dest="redirect_uris")
    parser.add_argument("--scopes", default="profile")
    args = parser.parse_args()

    scopes = [part.strip() for part in args.scopes.replace(" ", ",").split(",") if part.strip()]
    repo = DynamoAccountRepository(boto3.resource("dynamodb", region_name=REGION).Table(TABLE))
    try:
        record = repo.register_oauth_client(
            args.client_id, args.name, args.redirect_uris, scopes
        )
    except ValueError as error:
        sys.exit(str(error))
    print(f"registered {record['client_id']} ({record['name']})")
    print(f"  redirects: {', '.join(record['redirect_uris'])}")
    print(f"  scopes:    {', '.join(record['scopes'])}")


if __name__ == "__main__":
    main()
