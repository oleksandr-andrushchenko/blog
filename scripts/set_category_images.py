"""Assign reviewed category illustrations; dry-run by default.

Run with the scripts-production service in docker-compose.scripts.production.yml:
    python scripts/set_category_images.py PATH_TO_REVIEWED_ASSIGNMENTS.json --user-id USER_ID
Add --apply only after reviewing the output. To replace existing covers, export
with --write-plan, review the saved plan, then preview or apply it with --apply-plan.
"""

import argparse
from collections import Counter
import hashlib
import json
import mimetypes
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID

from botocore.exceptions import BotoCoreError, ClientError

from api_utils import get_image_dimensions, get_s3_client, save_public_file, update_category
from app_config import (
    get_dynamodb_endpoint, get_dynamodb_table_name, get_static_files_dir, get_static_s3_bucket, is_prod,
)
from basic_dtos import ImageFileDTO
from category_dtos import UpdateCategoryDTO
from maintenance_storage import configure_storage
from normalize_public_images import wait_for_variants
from shared_utils import (
    DynamoDBTransactionError, NotAuthenticatedError, NotAuthorizedError, Permission, UserBannedError, UserStatus,
    find_category, get_category, get_user, verify_authorization,
)


STATIC_ROOT = Path(__file__).resolve().parents[1] / "static"


def read_public_image(filename: str) -> bytes | None:
    if is_prod():
        try:
            response = get_s3_client().get_object(Bucket=get_static_s3_bucket(), Key=filename)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") not in {"NoSuchKey", "404", "NotFound"}:
                raise
        else:
            with response["Body"] as body:
                return body.read()
    else:
        target = Path(get_static_files_dir()) / filename
        try:
            return target.read_bytes()
        except FileNotFoundError:
            pass
    return None


def ensure_public_image(image: ImageFileDTO) -> None:
    """Reuse the upload service and refuse to overwrite different public bytes."""
    existing = read_public_image(image.filename)
    if existing is not None:
        if existing != image.content:
            raise ValueError("Public image already exists with different content")
        return
    save_public_file(image, filename=image.filename)


def read_assignments(assignments: Path) -> dict:
    items = json.loads(assignments.read_text())
    if not isinstance(items, dict) or not items:
        raise ValueError("Assignments must be a nonempty object mapping category slugs to static filenames")
    return items


def read_source(filename: str) -> ImageFileDTO:
    if not isinstance(filename, str) or not filename or Path(filename).name != filename:
        raise ValueError("Image filename must be a single static filename")
    root = STATIC_ROOT.resolve()
    source = (root / filename).resolve()
    if not source.is_relative_to(root):
        raise ValueError("Image must be inside the static directory")
    return ImageFileDTO(source.read_bytes(), filename)


def assignment_user(user_id: str):
    if is_prod() and not get_static_s3_bucket():
        raise ValueError("STATIC_S3_BUCKET must be configured")
    if not is_prod() and not get_static_files_dir():
        raise ValueError("STATIC_FILES_DIR must be configured")
    user = get_user(user_id)
    verify_authorization(user, Permission.UPDATE_CATEGORY)
    if user.status == UserStatus.BANNED:
        raise UserBannedError()
    return user


def run(assignments: Path, user_id: str, apply: bool = False) -> int:
    items = read_assignments(assignments)
    user = assignment_user(user_id)
    totals = Counter()
    for slug, filename in items.items():
        record = {"input": {"slug": slug, "filename": filename}}
        try:
            if not isinstance(filename, str) or not filename or Path(filename).name != filename:
                raise ValueError("Image filename must be a single static filename")
            category = get_category(slug)
            dto = UpdateCategoryDTO(image_action="replace", image_filename=filename)
            action = "skip" if category.image_filename == filename else "update"
            if category.image_filename and action == "update":
                raise ValueError("Category already has another image; review it before replacing")
            if action == "update":
                image = read_source(filename)
                if apply:
                    ensure_public_image(image)
                    update_category(category, dto, user, expected_image=category.image_filename)
            totals[action] += 1
            record["output"] = {
                "action": action, "service": "update_category", "category_slug": slug,
                "dto": dto.get_changes(), "user_id": user_id,
                "publication_intent": "update public category illustration" if action == "update" else None,
                "apply": apply,
            }
        except (PermissionError, BotoCoreError, ClientError, NotAuthenticatedError, NotAuthorizedError, UserBannedError):
            raise
        except Exception as exc:
            totals["error"] += 1
            record["error"] = {"type": type(exc).__name__, "reason": str(exc)}
        print(json.dumps(record))
    print(json.dumps({"totals": dict(totals)}))
    return 1 if totals["error"] else 0


def plan_target() -> dict:
    return {
        "kind": "category-covers",
        "stage": "production" if is_prod() else "local",
        "table": get_dynamodb_table_name(),
        "storage": get_static_s3_bucket() if is_prod() else str(Path(get_static_files_dir()).resolve()),
        "endpoint": None if is_prod() else get_dynamodb_endpoint(),
    }


def load_category(slug: str):
    category = find_category(slug, consistent_read=True)
    if category is None:
        raise ValueError(f"Unknown category: {slug}")
    if category.slug != slug:
        raise ValueError("Saved category slug differs from the reviewed key")
    return category


def reviewed_image(slug: str, filename: str) -> tuple[ImageFileDTO, str]:
    source = read_source(filename)
    digest = hashlib.sha256(source.content).hexdigest()
    # A later edit may delete the previous asset for this category.
    asset_id = UUID(hex=hashlib.sha256(f"{slug}:{digest}".encode()).hexdigest()[:32])
    width, height = get_image_dimensions(source.content)
    target = f"{asset_id}_{width}x{height}.{source.extension}"
    return ImageFileDTO(source.content, target), digest


def prepare_review(slug: str, filename: str) -> dict:
    category = load_category(slug)
    image, digest = reviewed_image(slug, filename)
    return {
        "slug": slug, "source": filename, "sha256": digest,
        "previous": category.image_filename, "filename": image.filename,
    }


def ensure_reviewed_image(image: ImageFileDTO) -> None:
    # Plan targets are content-addressed. Install only if absent so a concurrent
    # upload cannot overwrite bytes at a URL that may already be public.
    existing = read_public_image(image.filename)
    if existing is None:
        if is_prod():
            try:
                get_s3_client().put_object(
                    Bucket=get_static_s3_bucket(), Key=image.filename, Body=image.content, IfNoneMatch="*",
                    ContentType=mimetypes.guess_type(image.filename)[0], ContentDisposition="inline",
                )
            except ClientError as exc:
                status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
                if status not in {409, 412}:
                    raise
        else:
            target = Path(get_static_files_dir()) / image.filename
            with NamedTemporaryFile(dir=target.parent) as pending:
                pending.write(image.content)
                pending.flush()
                os.fchmod(pending.fileno(), 0o644)
                try:
                    os.link(pending.name, target)
                except FileExistsError:
                    pass
        existing = read_public_image(image.filename)
    if existing != image.content:
        raise ValueError("Public image is missing or has different content")
    if is_prod():
        wait_for_variants(get_s3_client(), get_static_s3_bucket(), image.filename)


def apply_review(item: dict, user, apply: bool) -> dict:
    category = load_category(item["slug"])
    image, digest = reviewed_image(category.slug, item["source"])
    if (digest, image.filename) != (item["sha256"], item["filename"]):
        raise ValueError("Source or upload filename changed after review")
    if category.image_filename == image.filename:
        if read_public_image(image.filename) != image.content:
            raise ValueError("Saved cover is missing or has different content")
        return {"action": "skip", "publication_intent": None}
    if category.image_filename != item["previous"]:
        raise ValueError("Category cover changed after review")

    dto = UpdateCategoryDTO(image_action="replace", image_filename=image.filename)
    if not apply:
        existing = read_public_image(image.filename)
        if existing is not None and existing != image.content:
            raise ValueError("Public image already exists with different content")
    if apply:
        ensure_reviewed_image(image)
        try:
            update_category(category, dto, user, preserve_previous_image=True, expected_image=item["previous"])
        except DynamoDBTransactionError as exc:
            if not exc.is_conditional():
                raise
            # Another run can complete the same review while its upload is in flight.
            if load_category(item["slug"]).image_filename != image.filename:
                raise ValueError("Category cover changed during assignment") from exc
        if load_category(item["slug"]).image_filename != image.filename:
            raise ValueError("Saved cover could not be verified")
    return {"action": "update", "service": "update_category", "dto": dto.get_changes(), "user_id": user.id,
            "expected_image": item["previous"], "preserve_previous_image": True,
            "publication_intent": "update public category illustration", "applied": apply}


def report_review(items, process):
    totals = Counter()
    results = []
    for item in items:
        record = {"input": item}
        try:
            output = process(item)
            totals[output["action"]] += 1
            record["output"] = output
            results.append(output)
        except (PermissionError, BotoCoreError, ClientError, NotAuthenticatedError, NotAuthorizedError, UserBannedError):
            raise
        except Exception as exc:
            totals["error"] += 1
            record["error"] = {"type": type(exc).__name__, "reason": str(exc)}
        print(json.dumps(record))
    print(json.dumps({"totals": dict(totals)}))
    return results, bool(totals["error"])


def write_plan(assignments: Path, destination: Path, user_id: str) -> int:
    assignment_user(user_id)
    items = ({"slug": slug, "source": filename} for slug, filename in read_assignments(assignments).items())
    reviews, failed = report_review(items, lambda item: {"action": "review", **prepare_review(
        item["slug"], item["source"])})
    if failed:
        return 1
    for review in reviews:
        del review["action"]
    with destination.open("x") as plan:
        json.dump({"version": 1, "target": plan_target(), "items": reviews}, plan, indent=2)
        plan.write("\n")
    return 0


def run_plan(path: Path, user_id: str, apply: bool = False) -> int:
    plan = json.loads(path.read_text())
    if not isinstance(plan, dict) or plan.get("version") != 1:
        raise ValueError("Invalid category cover plan")
    if plan.get("target") != plan_target():
        raise ValueError("Cover plan belongs to a different deployment or storage target")
    items = plan.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("Cover plan needs a nonempty list of assignments")
    user = assignment_user(user_id)
    _, failed = report_review(items, lambda item: apply_review(item, user, apply))
    return int(failed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("assignments", type=Path, nargs="?")
    parser.add_argument("--user-id", required=True)
    parser.add_argument("--apply", action="store_true")
    plan_options = parser.add_mutually_exclusive_group()
    plan_options.add_argument("--write-plan", type=Path)
    plan_options.add_argument("--apply-plan", type=Path)
    args = parser.parse_args()
    if (args.assignments is None) == (args.apply_plan is None):
        parser.error("provide the assignments file or --apply-plan")
    if args.write_plan and args.apply:
        parser.error("--write-plan is a review operation")
    configure_storage(static_bucket=True)
    if args.write_plan:
        raise SystemExit(write_plan(args.assignments, args.write_plan, args.user_id))
    if args.apply_plan:
        raise SystemExit(run_plan(args.apply_plan, args.user_id, args.apply))
    raise SystemExit(run(args.assignments, args.user_id, args.apply))
