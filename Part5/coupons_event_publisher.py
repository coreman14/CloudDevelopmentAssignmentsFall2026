import json
import os

import boto3
from botocore.exceptions import BotoCoreError, ClientError

# PutRecords accepts at most 500 records per call.
MAX_RECORDS_PER_REQUEST = 500


def _response(status_code, body):
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }


def _kinesis_client():
    options = {"region_name": os.environ.get("AWS_REGION", "us-east-1")}
    endpoint_url = os.environ.get("KINESIS_ENDPOINT_URL")
    if endpoint_url:
        options["endpoint_url"] = endpoint_url
    return boto3.client("kinesis", **options)


def _parse_coupons(event):
    """Return the list of coupons in the API Gateway event body.

    The body may be a single coupon object or a list of coupon objects.
    """
    body = event.get("body")
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except json.JSONDecodeError as error:
            raise ValueError("Request body must be valid JSON") from error
    if body is None:
        raise ValueError("Request body must include coupon information")

    coupons = body if isinstance(body, list) else [body]
    if not coupons:
        raise ValueError("Request body must include at least one coupon")
    if len(coupons) > MAX_RECORDS_PER_REQUEST:
        raise ValueError(
            f"A request can publish at most {MAX_RECORDS_PER_REQUEST} coupons"
        )
    for coupon in coupons:
        if not isinstance(coupon, dict):
            raise ValueError("Each coupon must be a JSON object")
        coupon_id = coupon.get("id")
        if not isinstance(coupon_id, str) or not coupon_id:
            raise ValueError("Each coupon must include a non-empty string id")
    return coupons


def lambda_handler(event, context):
    stream_name = os.environ.get("KINESIS_STREAM_NAME", "coupons")

    try:
        coupons = _parse_coupons(event or {})
    except ValueError as error:
        return _response(400, {"message": str(error)})

    # The coupon id is the partition key, so every event for the same coupon
    # lands on the same shard and stays in order.
    records = [
        {
            "Data": json.dumps(coupon).encode("utf-8"),
            "PartitionKey": coupon["id"],
        }
        for coupon in coupons
    ]

    try:
        result = _kinesis_client().put_records(StreamName=stream_name, Records=records)
    except (BotoCoreError, ClientError):
        return _response(502, {"message": "Unable to publish coupons to the stream"})

    published = []
    failed = []
    for coupon, record in zip(coupons, result.get("Records", [])):
        if record.get("ErrorCode"):
            failed.append(
                {
                    "id": coupon["id"],
                    "error_code": record["ErrorCode"],
                    "error_message": record.get("ErrorMessage"),
                }
            )
        else:
            published.append(
                {
                    "id": coupon["id"],
                    "shard_id": record.get("ShardId"),
                    "sequence_number": record.get("SequenceNumber"),
                }
            )

    body = {
        "stream": stream_name,
        "published_count": len(published),
        "failed_count": len(failed),
        "records": published,
    }
    if failed:
        body["failed_records"] = failed
        return _response(502, body)
    return _response(200, body)
