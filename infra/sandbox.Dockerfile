# The image PatchPilot runs repository tests in.
#
# The sandbox has no network (--network none), so a repository's test runner must
# already be in the image: the stock python:3.12-slim image has no pytest, and a
# `pip install pytest` setup command fails without network. This adds the common
# Python test tooling and nothing else.
#
#   docker build -f infra/sandbox.Dockerfile -t patchpilot-sandbox:py3.12 .
#   PATCHPILOT_SANDBOX_IMAGE=patchpilot-sandbox:py3.12
FROM python:3.12-slim-bookworm

RUN pip install --no-cache-dir "pytest>=8,<9" "pytest-asyncio>=0.23" "pytest-mock>=3.12"

# The sandbox runs as an unprivileged uid with a read-only root filesystem.
USER 10001:10001
WORKDIR /workspace
