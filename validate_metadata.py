#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import convert


REQUIRED_ALIASES = {
    "Lambda",
    "VPC",
    "EC2",
    "EBS",
    "EFS",
    "S3",
    "RDS",
    "DynamoDB",
    "Aurora",
    "Route 53",
    "CloudFront",
    "ALB",
    "NLB",
    "ELB",
    "NAT Gateway",
    "Transit Gateway",
    "API Gateway",
    "SQS",
    "SNS",
    "EventBridge",
    "Step Functions",
    "ECS",
    "EKS",
    "Fargate",
    "IAM",
    "IAM Identity Center",
    "SSO",
    "KMS",
    "Secrets Manager",
    "ACM",
    "CloudWatch",
    "CloudTrail",
    "Config",
    "Organizations",
    "Control Tower",
    "Systems Manager",
    "SSM",
    "CodeBuild",
    "CodePipeline",
    "CodeDeploy",
    "ECR",
}


def load_entries(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as file:
        data = json.load(file)
    if not isinstance(data, list):
        raise ValueError("metadata root must be a list")
    return data


def icon_names(source: Path) -> set[str]:
    names: set[str] = set()
    for svg in source.rglob("*.svg"):
        if convert.is_dark(svg):
            continue
        names.add(convert.derive_name(svg.stem).lower())
    return names


def validate(metadata: Path, source: Path | None) -> list[str]:
    entries = load_entries(metadata)
    errors: list[str] = []

    ids = [entry.get("serviceId") for entry in entries]
    for service_id in sorted({sid for sid in ids if ids.count(sid) > 1}):
        errors.append(f"duplicate serviceId: {service_id}")

    alias_to_service: dict[str, str] = {}
    for entry in entries:
        for field in ("serviceId", "officialName", "displayName", "category", "aliases"):
            if field not in entry:
                errors.append(f"{entry.get('serviceId', '<unknown>')} missing {field}")
        for alias in entry.get("aliases", []):
            key = alias.lower()
            previous = alias_to_service.setdefault(key, entry["serviceId"])
            if previous != entry["serviceId"]:
                errors.append(f"alias {alias!r} used by both {previous} and {entry['serviceId']}")

    all_aliases = {alias for entry in entries for alias in entry.get("aliases", [])}
    all_aliases.update(entry.get("displayName", "") for entry in entries)
    missing_aliases = sorted(REQUIRED_ALIASES - all_aliases)
    for alias in missing_aliases:
        errors.append(f"required alias missing: {alias}")

    if source:
        names = icon_names(source)
        for entry in entries:
            official = entry["officialName"].lower()
            display = entry["displayName"].lower()
            if official not in names and display not in names:
                errors.append(f"metadata entry has no matching icon: {entry['serviceId']} ({entry['officialName']})")

    return errors


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--metadata", type=Path, default=Path("metadata/aws-services.json"))
    parser.add_argument("--source", type=Path)
    args = parser.parse_args()

    errors = validate(args.metadata, args.source)
    if errors:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"metadata validation passed: {args.metadata}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
