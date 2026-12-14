# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

FROM ubuntu:22.04

ARG CONNEXT_VERSION=7.7.0
ARG ACT_REPO_URL=https://github.com/rtidgreenberg/act-sim-scope-infra.git
ARG ACT_REPO_REF=
ARG EMANE_VERSION=1.5.3
ARG EMANE_RELEASE=1
ARG EMANE_BUNDLE_SHA256=451f513d6dbfe80bbd7b9f5d9ca3ac66046edd593fd2251b8a2d6934a27ab26e

ENV DEBIAN_FRONTEND=noninteractive \
    NDDSHOME=/opt/rti.com/rti_connext_dds-${CONNEXT_VERSION} \
    RTI_LICENSE_FILE=/shared/rti_license.dat

RUN apt-get update \
    && apt-get install --no-install-recommends -y \
        ca-certificates \
        curl \
        git \
        gcc \
        g++ \
        make \
        cmake \
        iproute2 \
        libcap2-bin \
        libglib2.0-0 \
        libgtk2.0-0 \
        openjdk-11-jre-headless \
        python3 \
        python3-aiohttp \
        python3-pip \
        tshark \
    && rm -rf /var/lib/apt/lists/*

RUN setcap cap_net_raw=eip /usr/bin/dumpcap

RUN curl -fsSL -o /usr/share/keyrings/rti-official-archive.gpg \
        https://packages.rti.com/deb/official/repo.key \
    && printf 'deb [arch=%s signed-by=%s] %s %s main\n' \
        "$(dpkg --print-architecture)" \
        /usr/share/keyrings/rti-official-archive.gpg \
        https://packages.rti.com/deb/official \
        "$(. /etc/os-release && echo "$VERSION_CODENAME")" \
        > /etc/apt/sources.list.d/rti.list \
    && printf '%s\n' \
        'rti-connext-dds-7.7.0-common rti-connext-dds-7.7.0/license/accepted select true' \
        | debconf-set-selections \
    && apt-get update \
    && apt-get install --no-install-recommends -y rti-connext-dds-7.7.0 \
    && rm -rf /var/lib/apt/lists/*

RUN python3 -m pip install --no-cache-dir \
    "rti.connext==${CONNEXT_VERSION}"

RUN curl -fsSL -o /tmp/emane.tar.gz \
        "https://adjacentlink.com/downloads/emane/emane-${EMANE_VERSION}-release-${EMANE_RELEASE}.ubuntu-22_04.amd64.tar.gz" \
    && echo "${EMANE_BUNDLE_SHA256}  /tmp/emane.tar.gz" | sha256sum -c - \
    && mkdir /tmp/emane \
    && tar -xzf /tmp/emane.tar.gz -C /tmp/emane \
    && dpkg -i /tmp/emane/*/debs/ubuntu-22_04/amd64/*.deb || true \
    && apt-get update \
    && apt-get install --no-install-recommends -fy \
    && rm -rf /var/lib/apt/lists/* /tmp/emane /tmp/emane.tar.gz

RUN printf '%s\n' \
    'export NDDSHOME=/opt/rti.com/rti_connext_dds-7.7.0' \
    'export RTI_LICENSE_FILE=/shared/rti_license.dat' \
    'export PATH="$NDDSHOME/bin:$PATH"' \
    > /etc/profile.d/connext.sh

RUN if [ -n "$ACT_REPO_REF" ]; then \
        git clone --depth 1 --branch "$ACT_REPO_REF" "$ACT_REPO_URL" /opt/act-sim-scope-infra; \
    else \
        git clone --depth 1 "$ACT_REPO_URL" /opt/act-sim-scope-infra; \
    fi \
    && rm -rf /opt/act-sim-scope-infra/.git

WORKDIR /opt/act-sim-scope-infra
VOLUME ["/shared", "/workspace"]

CMD ["sleep", "infinity"]