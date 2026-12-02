"""Start, stop and inspect the stand's EC2 instances; create budget alerts.

Usage: python cloud_power.py {start|stop|status|budget}
Credentials and region come from the environment (loaded from ../.env by make).
Instances are selected by tag Project=kpi-thesis.
"""

from __future__ import annotations

import os
import sys

import boto3

REGION = os.environ.get("AWS_REGION", "eu-north-1")
TAG_FILTER = [{"Name": "tag:Project", "Values": ["kpi-thesis"]}]
BUDGET_LIMITS_USD = (50, 90)


def _instances(ec2):
    resp = ec2.describe_instances(Filters=TAG_FILTER)
    for reservation in resp["Reservations"]:
        for inst in reservation["Instances"]:
            if inst["State"]["Name"] == "terminated":
                continue
            name = next((t["Value"] for t in inst.get("Tags", []) if t["Key"] == "Name"), "?")
            yield name, inst


def status(ec2) -> None:
    for name, inst in _instances(ec2):
        print(
            f"{name:18} {inst['InstanceId']} {inst['State']['Name']:9} "
            f"type={inst['InstanceType']} public={inst.get('PublicIpAddress', '-')} "
            f"private={inst.get('PrivateIpAddress', '-')}"
        )


def power(ec2, action: str) -> None:
    ids = [inst["InstanceId"] for _, inst in _instances(ec2)]
    if not ids:
        print("no instances tagged Project=kpi-thesis")
        return
    if action == "start":
        ec2.start_instances(InstanceIds=ids)
        ec2.get_waiter("instance_running").wait(InstanceIds=ids)
    else:
        ec2.stop_instances(InstanceIds=ids)
        ec2.get_waiter("instance_stopped").wait(InstanceIds=ids)
    status(ec2)


def budget(session) -> None:
    account_id = session.client("sts").get_caller_identity()["Account"]
    budgets = session.client("budgets", region_name="us-east-1")
    existing = {b["BudgetName"] for b in budgets.describe_budgets(AccountId=account_id).get("Budgets", [])}
    email = os.environ.get("BUDGET_ALERT_EMAIL")
    if not email:
        sys.exit("set BUDGET_ALERT_EMAIL in .env")
    for limit in BUDGET_LIMITS_USD:
        name = f"kpi-thesis-{limit}usd"
        if name in existing:
            print(f"budget {name} exists")
            continue
        budgets.create_budget(
            AccountId=account_id,
            Budget={
                "BudgetName": name,
                "BudgetLimit": {"Amount": str(limit), "Unit": "USD"},
                "TimeUnit": "MONTHLY",
                "BudgetType": "COST",
            },
            NotificationsWithSubscribers=[
                {
                    "Notification": {
                        "NotificationType": "ACTUAL",
                        "ComparisonOperator": "GREATER_THAN",
                        "Threshold": 100.0,
                        "ThresholdType": "PERCENTAGE",
                    },
                    "Subscribers": [{"SubscriptionType": "EMAIL", "Address": email}],
                }
            ],
        )
        print(f"budget {name} created, alert to {email}")


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] not in {"start", "stop", "status", "budget"}:
        sys.exit(__doc__)
    session = boto3.session.Session(region_name=REGION)
    ec2 = session.client("ec2")
    action = sys.argv[1]
    if action == "status":
        status(ec2)
    elif action == "budget":
        budget(session)
    else:
        power(ec2, action)


if __name__ == "__main__":
    main()
