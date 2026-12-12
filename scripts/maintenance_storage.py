"""Resolve missing storage settings during maintenance command startup."""

import os


def configure_storage(*, static_bucket=False):
    from app_config import get_config, is_prod

    config = get_config()
    if is_prod() and (not config["dynamodb_table"] or (static_bucket and not config["static_s3_bucket"])):
        import boto3

        stack_name = os.environ.get("AWS_STACK")
        if not stack_name:
            raise ValueError("AWS_STACK is required to resolve production storage")
        cloudformation = boto3.Session().client("cloudformation")
        if not config["dynamodb_table"]:
            stack = cloudformation.describe_stacks(StackName=stack_name)["Stacks"][0]
            outputs = {output["OutputKey"]: output["OutputValue"] for output in stack["Outputs"]}
            config["dynamodb_table"] = outputs["DynamoDbTableName"]
        if static_bucket and not config["static_s3_bucket"]:
            resource = cloudformation.describe_stack_resource(StackName=stack_name, LogicalResourceId="SiteBucket")
            config["static_s3_bucket"] = resource["StackResourceDetail"]["PhysicalResourceId"]
    if not config["dynamodb_table"]:
        raise ValueError("DYNAMODB_TABLE is required")
