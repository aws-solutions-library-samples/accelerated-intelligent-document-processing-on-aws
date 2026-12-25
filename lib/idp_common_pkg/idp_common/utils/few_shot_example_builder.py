import logging
import os
from typing import Any, Dict, List, Optional

from idp_common import image, s3, s3_targets
from idp_common.config.models import IDPConfig
from idp_common.config.schema_constants import (
    LEGACY_ATTRIBUTES_PROMPT,
    LEGACY_CLASS_PROMPT,
    LEGACY_IMAGE_PATH,
    X_AWS_IDP_ATTRIBUTES_PROMPT,
    X_AWS_IDP_CLASS_PROMPT,
    X_AWS_IDP_EXAMPLES,
    X_AWS_IDP_IMAGE_PATH,
)
from idp_common.prompt_comments import strip_prompt_comments

logger = logging.getLogger(__name__)


def _example_field(example: Dict[str, Any], *keys: str) -> Any:
    """
    Read the first present key from a few-shot example.

    Example entries carry their fields under either the ``x-aws-idp-*`` names
    (what `docs/few-shot-examples.md` documents, and what a hand-authored or
    migrated v0.6 config uses) or the legacy camelCase names (what the UI's
    schema editor writes and what `config_library` presets contain). Both forms
    are accepted so examples are never silently ignored because of which spelling
    the config happens to use.

    Returns:
        The first non-None value found, or None.
    """
    for key in keys:
        value = example.get(key)
        if value is not None:
            return value
    return None


class ExampleImageLocationRefused(ValueError):
    """An example image path names a location examples may not be read from."""


def _assert_example_key(key: str) -> None:
    """Refuse an example key or folder that is empty or not a canonical relative path."""
    canonical = key[:-1] if key.endswith("/") else key
    if not canonical:
        raise ExampleImageLocationRefused(
            "an example image path must name a file or folder, not a whole bucket"
        )
    try:
        s3_targets.assert_relative_key(canonical, what="example image path")
    except ValueError as e:
        raise ExampleImageLocationRefused(str(e)) from None


def _assert_example_s3_location(image_path: str, config_bucket: Optional[str]) -> None:
    """Refuse an ``s3://`` example image path outside the Configuration bucket.

    A profile's examples are configuration, so their images are read from where
    configuration lives: the deployment's Configuration bucket
    (``CONFIGURATION_BUCKET``), never another bucket the function's role can read,
    such as the buckets that hold documents. Inside a Lambda function with no
    Configuration bucket configured every ``s3://`` path is refused. Outside one
    (a local run with no ``CONFIGURATION_BUCKET``) the path is read as given, with
    the caller's own credentials.
    """
    from idp_common.utils import parse_s3_uri

    try:
        bucket, key = parse_s3_uri(image_path)
    except Exception:  # noqa: BLE001 - an unparseable URI names no allowed location
        raise ExampleImageLocationRefused(
            "the example image path is not a valid S3 URI"
        ) from None
    if not config_bucket:
        if os.environ.get("AWS_LAMBDA_FUNCTION_NAME"):
            raise ExampleImageLocationRefused(
                "no Configuration bucket is configured to read example images from"
            )
        return
    if bucket != config_bucket:
        raise ExampleImageLocationRefused(
            "example images are read only from the Configuration bucket"
        )
    _assert_example_key(key)


def _get_image_files_from_path(image_path: str) -> List[str]:
    """
    Get list of image files from a path that could be a single file, directory, or S3 prefix.

    Every path is checked before anything is listed or read: an ``s3://`` path
    must be in the Configuration bucket (:func:`_assert_example_s3_location`), a
    relative path is a canonical key in that bucket, and a local path (``ROOT_DIR``)
    must stay inside ``ROOT_DIR``. A path outside those locations raises
    :class:`ExampleImageLocationRefused`, which the callers turn into a text-only
    example.

    Args:
        image_path: Path to image file, directory, or S3 prefix

    Returns:
        List of image file paths/URIs sorted by filename
    """
    from idp_common import deployment_env, s3

    config_bucket = deployment_env.getenv("CONFIGURATION_BUCKET")

    # Handle S3 URIs
    if image_path.startswith("s3://"):
        _assert_example_s3_location(image_path, config_bucket)
        # Check if it's a direct file or a prefix
        if image_path.endswith(
            (".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tiff", ".tif", ".webp")
        ):
            # Direct S3 file
            return [image_path]
        else:
            # S3 prefix - list all images
            return s3.list_images_from_path(image_path)
    else:
        # Handle local paths
        root_dir = os.environ.get("ROOT_DIR")

        if config_bucket:
            # Use environment bucket with imagePath as key
            _assert_example_key(image_path)
            s3_uri = f"s3://{config_bucket}/{image_path}"

            # Check if it's a direct file or a prefix
            if image_path.endswith(
                (".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tiff", ".tif", ".webp")
            ):
                # Direct S3 file
                return [s3_uri]
            else:
                # S3 prefix - list all images
                return s3.list_images_from_path(s3_uri)
        elif root_dir:
            # Use relative path from ROOT_DIR, and only inside it: an absolute path
            # or a ".." that climbs out names a file outside the configuration tree.
            root = os.path.realpath(root_dir)
            full_path = os.path.realpath(os.path.join(root, image_path))
            if os.path.commonpath([root, full_path]) != root:
                raise ExampleImageLocationRefused(
                    "the example image path is outside ROOT_DIR"
                )

            if os.path.isfile(full_path):
                # Single local file
                return [full_path]
            elif os.path.isdir(full_path):
                # Local directory - list all images
                return s3.list_images_from_path(full_path)
            else:
                # Path doesn't exist
                logger.warning(f"Image path does not exist: {full_path}")
                return []
        else:
            raise ValueError(
                "No CONFIGURATION_BUCKET or ROOT_DIR set. Cannot read example images from local filesystem."
            )


def build_few_shot_examples_content(config: IDPConfig) -> List[Dict[str, Any]]:
    """
    Build content items for few-shot examples from the configuration.

    Returns:
        List of content items containing text and image content for examples
    """
    content = []
    classes = config.classes or []

    for schema in classes:
        # Examples are stored directly on the schema object
        examples = schema.get(X_AWS_IDP_EXAMPLES, [])
        for example in examples:
            # {# ... #} comments are removed here too, so a configuration handed
            # to a service directly does not send them (see prompt_comments).
            class_prompt = strip_prompt_comments(
                _example_field(example, X_AWS_IDP_CLASS_PROMPT, LEGACY_CLASS_PROMPT)
            )

            # Only process this example if it has a non-empty class_prompt
            if not class_prompt or not class_prompt.strip():
                logger.info(
                    f"Skipping example with empty classPrompt: {example.get('name')}"
                )
                continue

            content.append({"text": class_prompt})

            image_path = _example_field(
                example, X_AWS_IDP_IMAGE_PATH, LEGACY_IMAGE_PATH
            )
            if image_path:
                try:
                    # Load image content from the path

                    # Get list of image files from the path (supports directories/prefixes)
                    image_files = _get_image_files_from_path(image_path)

                    # Process each image file
                    for image_file_path in image_files:
                        try:
                            # Load image content
                            if image_file_path.startswith("s3://"):
                                # Direct S3 URI
                                image_content = s3.get_binary_content(image_file_path)
                            else:
                                # Local file
                                with open(image_file_path, "rb") as f:
                                    image_content = f.read()

                            # Prepare image content for Bedrock
                            image_attachment = image.prepare_bedrock_image_attachment(
                                image_content
                            )
                            content.append(image_attachment)

                        except Exception as e:
                            logger.warning(
                                f"Failed to load image {image_file_path}: {e}"
                            )
                            continue

                except Exception as e:
                    # Degrade to a text-only example rather than failing the whole
                    # inference. An example's imagePath can easily be unreachable
                    # (config copied between accounts/partitions, bucket deleted,
                    # missing s3:GetObject), and a prompt that merely *offers* the
                    # {FEW_SHOT_EXAMPLES} placeholder must not turn that into a
                    # failed document. Per-file failures already warn-and-continue
                    # inside the loop; this covers listing/resolution failures.
                    logger.warning(
                        f"Failed to load example images from {image_path}: {e} — "
                        f"using example '{example.get('name')}' without images"
                    )

    return content


def build_few_shot_extraction_examples_content(
    target_class: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """
    Build content items for few-shot examples for extraction from a specific class schema.
    Uses attributesPrompt from examples.

    Args:
        target_class: The JSON Schema for the target document class

    Returns:
        List of content items containing text and image content for examples
    """
    content = []

    # Get examples from the schema
    examples = target_class.get(X_AWS_IDP_EXAMPLES, [])

    for example in examples:
        # For extraction, use attributesPrompt instead of classPrompt
        attributes_prompt = strip_prompt_comments(
            _example_field(
                example, X_AWS_IDP_ATTRIBUTES_PROMPT, LEGACY_ATTRIBUTES_PROMPT
            )
        )

        # Only process this example if it has a non-empty attributesPrompt
        if not attributes_prompt or not attributes_prompt.strip():
            logger.info(
                f"Skipping example with empty attributesPrompt: {example.get('name')}"
            )
            continue

        content.append({"text": attributes_prompt})

        image_path = _example_field(example, X_AWS_IDP_IMAGE_PATH, LEGACY_IMAGE_PATH)
        if image_path:
            try:
                # Get list of image files from the path (supports directories/prefixes)
                image_files = _get_image_files_from_path(image_path)

                # Process each image file
                for image_file_path in image_files:
                    try:
                        # Load image content
                        if image_file_path.startswith("s3://"):
                            # Direct S3 URI
                            image_content = s3.get_binary_content(image_file_path)
                        else:
                            # Local file
                            with open(image_file_path, "rb") as f:
                                image_content = f.read()

                        # Prepare image content for Bedrock
                        image_attachment = image.prepare_bedrock_image_attachment(
                            image_content
                        )
                        content.append(image_attachment)

                    except Exception as e:
                        logger.warning(f"Failed to load image {image_file_path}: {e}")
                        continue

            except Exception as e:
                # Degrade to a text-only example rather than failing extraction —
                # see the matching comment in build_few_shot_examples_content.
                logger.warning(
                    f"Failed to load example images from {image_path}: {e} — "
                    f"using example '{example.get('name')}' without images"
                )

    return content
