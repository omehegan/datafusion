# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: See the NOTICE file distributed with this work for additional information regarding copyright ownership
# SPDX-FileContributor: Licensed to the Apache Software Foundation (ASF) under one or more contributor license agreements

FROM rust:1.99.1-bookworm@sha256:4715c3ad743951a3cea90e8b432f2a17e0ef5f3f3c3abf75108879e783b396f0

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bash ca-certificates cmake curl git jq libprotobuf-dev libssl-dev pkg-config \
        protobuf-compiler python3 time unzip \
    && rm -rf /var/lib/apt/lists/*

RUN rustup component add clippy rustfmt llvm-tools-preview

RUN curl --fail --location --retry 3 \
        https://github.com/taiki-e/cargo-llvm-cov/releases/download/v0.9.4/cargo-llvm-cov-x86_64-unknown-linux-gnu.tar.gz \
        --output /tmp/cargo-llvm-cov.tar.gz \
    && echo 'd01fe75620737e7319bedcee93cd3a44d312ed0c0702cff6d4ea3e1a1f98b482  /tmp/cargo-llvm-cov.tar.gz' | sha256sum --check \
    && tar -xzf /tmp/cargo-llvm-cov.tar.gz -C /usr/local/cargo/bin cargo-llvm-cov \
    && rm /tmp/cargo-llvm-cov.tar.gz
