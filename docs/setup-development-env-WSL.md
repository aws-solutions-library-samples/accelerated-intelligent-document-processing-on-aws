---
title: "Development Environment Setup Guide on Windows using WSL"
description: "Development environment setup for Windows Subsystem for Linux"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Development Environment Setup Guide on Windows using WSL

## Introduction  
This guide establishes a WSL-based development environment on Windows, specifically designed for the GenAI IDP accelerator.

**Purpose**: Provides a Linux development environment directly on Windows without virtualization overhead, combining native Windows tools with a complete Linux development stack.

**When to use this guide**:
- You're developing on Windows and need Linux compatibility
- You want to avoid Docker Desktop or VM overhead
- You need consistent behavior with the project's Linux-based AWS infrastructure
- You prefer integrated Windows/Linux development workflows

**What you'll achieve**: A seamless development setup where you can use Windows tools (VS Code, browsers, file explorers) while running the GenAI IDP accelerator in a native Linux environment.

## Prerequisites

**Official Microsoft WSL Installation Guide**: https://docs.microsoft.com/en-us/windows/wsl/install

## Step 1: Enable WSL on Windows

### 1.1 Install WSL with Ubuntu
1. Open PowerShell as Administrator
2. Run the installation command:
```bash
wsl --install -d Ubuntu 
```  
3. Complete Ubuntu setup with username/password 
4. You will enter into linux shell directly, then go to your WSL home directory using ``` cd ~ ```

## Step 2: Clone Repository and Run Setup Script

### 2.1  Clone Repository
```
git clone https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws
```
```
cd accelerated-intelligent-document-processing-on-aws
```

### 2.2 Run Automated Setup Script
```
./scripts/setup/wsl_setup.sh
```
This script automatically installs:
- Git, Python 3, pip, and build tools
- Node.js 26
- AWS CLI v2
- AWS SAM CLI

After running the setup script, go to your WSL home directory using ```cd ~```

## Step 3: Complete Manual Setup

### 3.1 Install uv
`make setup-venv`, which installs the Python packages in step 4.2, needs
[`uv`](https://docs.astral.sh/uv/) on `PATH`: it reads the dependency lock, so the
installed versions are the ones CI tests. Install it as the uv documentation
describes, then confirm it is found:
```bash
uv --version
```

### 3.2 Install Docker
`idp-cli publish` builds every Lambda function's container image (arm64) on this
machine, so it needs Docker with a running daemon and the buildx plugin; the setup
script does not install them. Either install Docker Engine inside the Ubuntu
distribution from [Docker's apt repository](https://docs.docker.com/engine/install/ubuntu/)
(the `docker-ce` and `docker-buildx-plugin` packages), which needs no Docker Desktop,
and add yourself to the `docker` group (`sudo usermod -aG docker $USER`, then open a
new WSL shell), or turn on Docker Desktop's WSL 2 integration for this distribution.
After `make setup-venv` in step 4.2, confirm the toolchain:
```bash
make check-build-tools
```
Two optional images run arm64 commands while they build. From an x86_64 machine the
Strands Decider image is built in an AWS CodeBuild build in your account, and the Test
Set Generator image too unless QEMU is registered for arm64; see
[Deployment](./deployment.md#images-whose-build-runs-arm64-code-the-remote-arm64-builder)
for the permissions, or leave them out with `IDP_SKIP_DOCKERFILE_IMAGES=1`.

### 3.3 Configure AWS CLI
```bash
aws configure
```
Enter your AWS credentials when prompted. Refer to: https://docs.aws.amazon.com/cli/latest/userguide/getting-started-quickstart.html

## Step 4: Test the Setup

### 4.1 Verify All Tools
```bash
# Check versions
python3 --version (Example: Python 3.12.3)
aws --version (Example: aws-cli/2.28.26)
sam --version (Example: SAM CLI, version 1.143.0)
node --version (Example: v26.13.1)
npm --version (Example: 11.0.0)
```
### 4.2 Install the IDP CLI

From the repository root, create the virtual environment and install into it:

```bash
cd accelerated-intelligent-document-processing-on-aws
make setup-venv
source .venv/bin/activate
```

> **Note**: This installs the `idp-cli` command along with all required Python dependencies, and the Python tools the lint and test targets use. When Node.js 26 or later is on `PATH`, it also installs the web UI and docs-site npm dependencies and the `basedpyright` type checker; without Node it prints a warning and finishes. `make setup-node` installs the Node side on its own and fails on any error. It installs every first-party package from `lib/` in one pass, at the versions the dependency lock records, and then checks that none of them came from the package index. See [Installing First-Party Packages Safely](dependency-confusion.md) for why that matters.

### 4.3 Test Build Process

```bash
# Test CLI help
idp-cli publish --help

# Test build
idp-cli publish --source-dir . --region us-east-1
```

### 4.4 Troubleshooting Build Issues
If the build fails, use the `--verbose` flag:
```bash
idp-cli publish --source-dir . --region us-east-1 --verbose
```

The verbose flag shows:
- Exact SAM build commands being executed
- Complete error output from failed builds
- Python version compatibility issues
- Missing dependencies or configuration problems

> **Note**: The legacy `publish.py` script is deprecated. Use `idp-cli publish` for all new builds.

## Step 5: Install Visual Studio Code on Local Machine for using WSL as a terminal
### Visit the official website: Go to [https://code.visualstudio.com/](https://code.visualstudio.com/)
Download: Click the "Download for Windows" button 
- This will download the User Installer (recommended for most users) 
- File name will be something like VSCodeUserSetup-x64-1.x.x.exe  

Install:   
   - Run the downloaded installer  
   - Choose installation location (default is recommended)  

Launch: Click "Launch Visual Studio Code" when installation completes

### Install VSCode Extensions
Install **WSL** extension

### Open Project in WSL
From WSL terminal, navigate to project and open in VSCode
```
cd accelerated-intelligent-document-processing-on-aws
```