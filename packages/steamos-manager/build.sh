#!/usr/bin/bash
# Runs inside the builder container. See ../build-local.sh for the contract.
set -euxo pipefail

source ./BASE.env

rm -rf out
mkdir -p out

export HOME=/tmp
dnf -y install rpm-build rpmdevtools spectool "dnf-command(builddep)" git-core
rpmdev-setuptree
cat >/etc/rpm/macros.armada <<EOF
%_buildhost armada-builder
%packager Armada
%vendor Armada
EOF
cp /work/steamos-manager.spec ~/rpmbuild/SPECS/
sed -i "s/^Version:.*/Version:        ${VERSION}/" ~/rpmbuild/SPECS/steamos-manager.spec
cp /work/patches/*.patch ~/rpmbuild/SOURCES/
cp /work/platform.toml /work/devices/*.toml ~/rpmbuild/SOURCES/
git init -q /tmp/steamos-manager-src
git -C /tmp/steamos-manager-src fetch -q --depth 1 https://gitlab.steamos.cloud/holo/steamos-manager.git "${COMMIT}"
git -C /tmp/steamos-manager-src archive --format=tar.gz --prefix="steamos-manager-${COMMIT}/" -o "$HOME/rpmbuild/SOURCES/steamos-manager-${COMMIT}.tar.gz" FETCH_HEAD
rm -rf /tmp/steamos-manager-src
dnf -y builddep --define "commit ${COMMIT}" ~/rpmbuild/SPECS/steamos-manager.spec
rpmbuild -bb --define "commit ${COMMIT}" ~/rpmbuild/SPECS/steamos-manager.spec
cp ~/rpmbuild/RPMS/*/steamos-manager-[0-9]*.armada.*.rpm /work/out/
