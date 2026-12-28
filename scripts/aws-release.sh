#!/bin/bash
set -e
set -x

# The release carries the two dockerfile-recipe images (the decision-model
# decider, with its model weights, and the Test Set Generator's container). From
# an x86_64 host each publish builds them in the remote arm64 builder, an AWS
# CodeBuild build in the publishing account, so the publishing identity needs its
# permissions (docs/release-runbook.md, section 1.4). The first publish builds
# them and the later ones reuse the local image cache. IDP_SKIP_DOCKERFILE_IMAGES=1
# leaves them out on purpose; a value that is neither an opt-out nor empty is
# refused, so a typo cannot change what the release contains.
# Compared lower-cased, as the publisher compares it.
#
# --terraform --headless publishes the standard Terraform module and the headless
# one beside it, each with its versions index and -latest.json pointer, so a
# Terraform deployment without a web UI, Cognito or knowledge base can use the
# released module (issue #2296). scripts/release.py checks both pointers in every
# Region after the publish.
images_choice=$(printf '%s' "${IDP_SKIP_DOCKERFILE_IMAGES:-}" | tr '[:upper:]' '[:lower:]')
case "$images_choice" in
1 | true | yes | y | on)
	export IDP_SKIP_DOCKERFILE_IMAGES=1
	echo "dockerfile-recipe images: LEFT OUT (IDP_SKIP_DOCKERFILE_IMAGES is set)" >&2
	;;
"" | 0 | false | no | n | off)
	export IDP_SKIP_DOCKERFILE_IMAGES=0
	echo "dockerfile-recipe images: included" >&2
	;;
*)
	echo "IDP_SKIP_DOCKERFILE_IMAGES is '$IDP_SKIP_DOCKERFILE_IMAGES'; set it to 1 to leave the dockerfile-recipe images out, or unset it" >&2
	exit 2
	;;
esac

idp-cli publish --source-dir . --bucket-basename aws-ml-blog --prefix artifacts/genai-idp --region us-west-2 --public --terraform --headless
idp-cli publish --source-dir . --bucket-basename aws-ml-blog --prefix artifacts/genai-idp --region us-east-1 --public --terraform --headless
idp-cli publish --source-dir . --bucket-basename aws-ml-blog --prefix artifacts/genai-idp --region eu-central-1 --public --terraform --headless
idp-cli publish --source-dir . --bucket-basename aws-bigdata-blog-replica --prefix artifacts/genai-idp --region ca-central-1 --public --terraform --headless

