import json
import os

import boto3
from botocore.exceptions import BotoCoreError, ClientError

DEFAULT_MESSAGE = "A new coupon is available"
# SNS subjects are limited to 100 printable characters on one line.
MAX_SUBJECT_LENGTH = 100


def _response(status_code, body):
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }


def _sns_client():
    options = {"region_name": os.environ.get("AWS_REGION", "us-east-1")}
    endpoint_url = os.environ.get("SNS_ENDPOINT_URL")
    if endpoint_url:
        options["endpoint_url"] = endpoint_url
    return boto3.client("sns", **options)


def _parse_notification(event):
    """Return (coupon_id, message) from the API Gateway event body."""
    body = event.get("body")
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except json.JSONDecodeError as error:
            raise ValueError("Request body must be valid JSON") from error
    if not isinstance(body, dict):
        raise ValueError("Request body must be a JSON object")

    coupon_id = body.get("coupon_id")
    if not isinstance(coupon_id, str) or not coupon_id.strip():
        raise ValueError("Request body must include a non-empty coupon_id")

    message = body.get("message", DEFAULT_MESSAGE)
    if not isinstance(message, str) or not message.strip():
        raise ValueError("message must be a non-empty string")

    return coupon_id.strip(), message


def _subject(coupon_id):
    subject = " ".join(f"Coupon {coupon_id}".split())
    return subject[:MAX_SUBJECT_LENGTH]


def lambda_handler(event, context):
    topic_arn = os.environ.get("SNS_TOPIC_ARN")
    if not topic_arn:
        raise RuntimeError("SNS_TOPIC_ARN must be set")

    try:
        coupon_id, message = _parse_notification(event or {})
    except ValueError as error:
        return _response(400, {"message": str(error)})

    try:
        result = _sns_client().publish(
            TopicArn=topic_arn,
            Subject=_subject(coupon_id),
            Message=message,
            MessageAttributes={
                "coupon_id": {"DataType": "String", "StringValue": coupon_id}
            },
        )
    except (BotoCoreError, ClientError):
        return _response(502, {"message": "Unable to send the coupon notification"})

    return _response(
        200,
        {
            "message_id": result["MessageId"],
            "topic_arn": topic_arn,
            "coupon_id": coupon_id,
            "message": message,
        },
    )
