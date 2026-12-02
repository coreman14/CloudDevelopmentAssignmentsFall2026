import json
import os
import unittest
from unittest.mock import MagicMock, patch

from botocore.exceptions import ClientError

from Part5 import coupons_event_publisher, coupons_notification_sender

TOPIC_ARN = "arn:aws:sns:us-east-1:000000000000:coupons"


class CouponsEventPublisherTest(unittest.TestCase):
    def setUp(self):
        self.environment_patch = patch.dict(
            os.environ,
            {"AWS_REGION": "us-east-1", "KINESIS_STREAM_NAME": "coupons"},
        )
        self.environment_patch.start()
        self.addCleanup(self.environment_patch.stop)

        self.kinesis = MagicMock()
        self.client_patch = patch(
            "Part5.coupons_event_publisher.boto3.client", return_value=self.kinesis
        )
        self.client_factory = self.client_patch.start()
        self.addCleanup(self.client_patch.stop)

    def test_publishes_each_coupon_with_its_id_as_partition_key(self):
        coupons = [
            {"id": "coupon-301", "name": "Winter warm-up"},
            {"id": "coupon-302", "name": "Holiday gift card bonus"},
        ]
        self.kinesis.put_records.return_value = {
            "FailedRecordCount": 0,
            "Records": [
                {"ShardId": "shardId-000000000001", "SequenceNumber": "1"},
                {"ShardId": "shardId-000000000004", "SequenceNumber": "2"},
            ],
        }

        response = coupons_event_publisher.lambda_handler(
            {"body": json.dumps(coupons)}, None
        )
        body = json.loads(response["body"])

        self.assertEqual(response["statusCode"], 200)
        self.client_factory.assert_called_once_with("kinesis", region_name="us-east-1")
        self.kinesis.put_records.assert_called_once_with(
            StreamName="coupons",
            Records=[
                {"Data": json.dumps(coupons[0]).encode(), "PartitionKey": "coupon-301"},
                {"Data": json.dumps(coupons[1]).encode(), "PartitionKey": "coupon-302"},
            ],
        )
        self.assertEqual(body["stream"], "coupons")
        self.assertEqual(body["published_count"], 2)
        self.assertEqual(body["failed_count"], 0)
        self.assertEqual(
            body["records"][1],
            {
                "id": "coupon-302",
                "shard_id": "shardId-000000000004",
                "sequence_number": "2",
            },
        )

    def test_accepts_a_single_coupon_object(self):
        self.kinesis.put_records.return_value = {
            "FailedRecordCount": 0,
            "Records": [{"ShardId": "shardId-000000000000", "SequenceNumber": "1"}],
        }

        response = coupons_event_publisher.lambda_handler(
            {"body": '{"id":"coupon-301"}'}, None
        )

        self.assertEqual(response["statusCode"], 200)
        records = self.kinesis.put_records.call_args.kwargs["Records"]
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["PartitionKey"], "coupon-301")

    def test_uses_configured_endpoint(self):
        self.kinesis.put_records.return_value = {"Records": [{}]}
        with patch.dict(
            os.environ, {"KINESIS_ENDPOINT_URL": "http://localhost.localstack.cloud:4566"}
        ):
            coupons_event_publisher.lambda_handler({"body": '{"id":"c-1"}'}, None)

        self.client_factory.assert_called_once_with(
            "kinesis",
            region_name="us-east-1",
            endpoint_url="http://localhost.localstack.cloud:4566",
        )

    def test_rejects_invalid_requests(self):
        for body in ["not-json", None, "[]", '["text"]', '{"name":"no id"}', '{"id":""}']:
            with self.subTest(body=body):
                response = coupons_event_publisher.lambda_handler({"body": body}, None)
                self.assertEqual(response["statusCode"], 400)
        self.kinesis.put_records.assert_not_called()

    def test_reports_records_that_kinesis_rejected(self):
        self.kinesis.put_records.return_value = {
            "FailedRecordCount": 1,
            "Records": [
                {"ShardId": "shardId-000000000000", "SequenceNumber": "1"},
                {
                    "ErrorCode": "ProvisionedThroughputExceededException",
                    "ErrorMessage": "Rate exceeded",
                },
            ],
        }

        response = coupons_event_publisher.lambda_handler(
            {"body": '[{"id":"c-1"},{"id":"c-2"}]'}, None
        )
        body = json.loads(response["body"])

        self.assertEqual(response["statusCode"], 502)
        self.assertEqual(body["published_count"], 1)
        self.assertEqual(body["failed_records"][0]["id"], "c-2")

    def test_returns_bad_gateway_when_stream_is_unavailable(self):
        self.kinesis.put_records.side_effect = ClientError(
            {"Error": {"Code": "ResourceNotFoundException"}}, "PutRecords"
        )

        response = coupons_event_publisher.lambda_handler(
            {"body": '{"id":"coupon-301"}'}, None
        )

        self.assertEqual(response["statusCode"], 502)


class CouponsNotificationSenderTest(unittest.TestCase):
    def setUp(self):
        self.environment_patch = patch.dict(
            os.environ, {"AWS_REGION": "us-east-1", "SNS_TOPIC_ARN": TOPIC_ARN}
        )
        self.environment_patch.start()
        self.addCleanup(self.environment_patch.stop)

        self.sns = MagicMock()
        self.sns.publish.return_value = {"MessageId": "message-1"}
        self.client_patch = patch(
            "Part5.coupons_notification_sender.boto3.client", return_value=self.sns
        )
        self.client_patch.start()
        self.addCleanup(self.client_patch.stop)

    def test_publishes_coupon_notification_to_topic(self):
        response = coupons_notification_sender.lambda_handler(
            {
                "body": json.dumps(
                    {"coupon_id": "coupon-301", "message": "A new coupon is available"}
                )
            },
            None,
        )

        self.assertEqual(response["statusCode"], 200)
        self.sns.publish.assert_called_once_with(
            TopicArn=TOPIC_ARN,
            Subject="Coupon coupon-301",
            Message="A new coupon is available",
            MessageAttributes={
                "coupon_id": {"DataType": "String", "StringValue": "coupon-301"}
            },
        )
        self.assertEqual(
            json.loads(response["body"]),
            {
                "message_id": "message-1",
                "topic_arn": TOPIC_ARN,
                "coupon_id": "coupon-301",
                "message": "A new coupon is available",
            },
        )

    def test_defaults_to_new_coupon_message(self):
        response = coupons_notification_sender.lambda_handler(
            {"body": '{"coupon_id":"coupon-302"}'}, None
        )

        self.assertEqual(response["statusCode"], 200)
        self.assertEqual(
            self.sns.publish.call_args.kwargs["Message"], "A new coupon is available"
        )

    def test_rejects_invalid_requests(self):
        for body in [
            "not-json",
            None,
            "[]",
            '{"message":"A new coupon is available"}',
            '{"coupon_id":"  "}',
            '{"coupon_id":"coupon-301","message":""}',
        ]:
            with self.subTest(body=body):
                response = coupons_notification_sender.lambda_handler(
                    {"body": body}, None
                )
                self.assertEqual(response["statusCode"], 400)
        self.sns.publish.assert_not_called()

    def test_keeps_subject_within_sns_limit(self):
        coupon_id = "c" * 150
        coupons_notification_sender.lambda_handler(
            {"body": json.dumps({"coupon_id": coupon_id})}, None
        )

        subject = self.sns.publish.call_args.kwargs["Subject"]
        self.assertLessEqual(len(subject), 100)

    def test_returns_bad_gateway_when_publish_fails(self):
        self.sns.publish.side_effect = ClientError(
            {"Error": {"Code": "AuthorizationError"}}, "Publish"
        )

        response = coupons_notification_sender.lambda_handler(
            {"body": '{"coupon_id":"coupon-301"}'}, None
        )

        self.assertEqual(response["statusCode"], 502)

    def test_requires_topic_arn_configuration(self):
        with patch.dict(os.environ, {"SNS_TOPIC_ARN": ""}):
            with self.assertRaises(RuntimeError):
                coupons_notification_sender.lambda_handler(
                    {"body": '{"coupon_id":"coupon-301"}'}, None
                )


if __name__ == "__main__":
    unittest.main()
