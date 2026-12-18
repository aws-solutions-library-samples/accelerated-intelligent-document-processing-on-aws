#!/bin/bash
set -e
set -x

# The two dockerfile-recipe images (the decision-model decider, which carries
# third-party model weights, and the Test Set Generator's container) stay out of the
# public release until a decision to redistribute them is made; without this a
# publish from any host would build them, in CodeBuild if need be. A customer's own
# publish builds them. See docs/deployment.md.
export IDP_SKIP_DOCKERFILE_IMAGES="${IDP_SKIP_DOCKERFILE_IMAGES:-1}"

idp-cli publish --source-dir . --bucket-basename aws-ml-blog --prefix artifacts/genai-idp --region us-west-2 --public --terraform
idp-cli publish --source-dir . --bucket-basename aws-ml-blog --prefix artifacts/genai-idp --region us-east-1 --public --terraform
idp-cli publish --source-dir . --bucket-basename aws-ml-blog --prefix artifacts/genai-idp --region eu-central-1 --public --terraform
idp-cli publish --source-dir . --bucket-basename aws-bigdata-blog-replica --prefix artifacts/genai-idp --region ca-central-1 --public --terraform

