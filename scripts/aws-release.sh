#!/bin/bash
set -e
set -x

# The single switch for whether the release carries the two dockerfile-recipe
# images (the decision-model decider, with its model weights, and the Test Set
# Generator's container): skip (the default until the maintainer decides) or
# include. `make release DOCKERFILE_IMAGES=include` sets it. With include, a
# publish from a host that cannot run their arm64 build steps builds them in
# AWS CodeBuild in the publishing account (docs/deployment.md). A customer's own
# publish builds them either way. Nothing else in the release reads it.
RELEASE_DOCKERFILE_IMAGES="${RELEASE_DOCKERFILE_IMAGES:-skip}"
case "$RELEASE_DOCKERFILE_IMAGES" in
skip) export IDP_SKIP_DOCKERFILE_IMAGES=1 ;;
include) export IDP_SKIP_DOCKERFILE_IMAGES=0 ;;
*)
	echo "RELEASE_DOCKERFILE_IMAGES is '$RELEASE_DOCKERFILE_IMAGES'; it must be skip or include" >&2
	exit 2
	;;
esac

idp-cli publish --source-dir . --bucket-basename aws-ml-blog --prefix artifacts/genai-idp --region us-west-2 --public --terraform
idp-cli publish --source-dir . --bucket-basename aws-ml-blog --prefix artifacts/genai-idp --region us-east-1 --public --terraform
idp-cli publish --source-dir . --bucket-basename aws-ml-blog --prefix artifacts/genai-idp --region eu-central-1 --public --terraform
idp-cli publish --source-dir . --bucket-basename aws-bigdata-blog-replica --prefix artifacts/genai-idp --region ca-central-1 --public --terraform

