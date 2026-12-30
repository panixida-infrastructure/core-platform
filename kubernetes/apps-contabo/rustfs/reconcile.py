import json
import os
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError


def rules(s3, bucket):
    try:
        return s3.get_bucket_lifecycle_configuration(Bucket=bucket)["Rules"]
    except ClientError as error:
        if error.response["Error"]["Code"] != "NoSuchLifecycleConfiguration":
            raise
        return []


def reconcile(s3, bucket, managed):
    try:
        s3.head_bucket(Bucket=bucket)
    except ClientError as error:
        if error.response["Error"]["Code"] != "404":
            raise
        s3.create_bucket(Bucket=bucket)

    if s3.get_bucket_versioning(Bucket=bucket).get("Status") != "Enabled":
        s3.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
    if s3.get_bucket_versioning(Bucket=bucket).get("Status") != "Enabled":
        raise RuntimeError("Bucket versioning is not enabled")

    current = rules(s3, bucket)
    if managed not in current:
        desired = [rule for rule in current if rule.get("ID") != managed["ID"]] + [managed]
        s3.put_bucket_lifecycle_configuration(Bucket=bucket, LifecycleConfiguration={"Rules": desired})
        if rules(s3, bucket) != desired:
            raise RuntimeError("Bucket lifecycle differs from the requested rules")


if __name__ == "__main__":
    client = boto3.client(
        "s3", endpoint_url="http://rustfs-svc.rustfs.svc:9000", region_name="us-east-1",
        aws_access_key_id=os.environ["RUSTFS_ACCESS_KEY"],
        aws_secret_access_key=os.environ["RUSTFS_SECRET_KEY"],
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )
    rule_file = Path(__file__).with_name("storage-noncurrent-versions.json")
    reconcile(client, "tactical-heroes-files", json.loads(rule_file.read_text()))
