#!/usr/bin/bash
# Runs inside the builder container. See ../build-local.sh for the contract.
# ccache at /ccache: a cache mount in the stage, a bind mount locally.
set -euxo pipefail

source ./BASE.env
source /src/toolchain.env

SRPM_NVR="$SRPM"
SRPM_VER="${SRPM_NVR#mesa-}"
SRPM_VER="${SRPM_VER%%-*}"
MESA_VER="${VERSION:-${SRPM_VER}}"
SOURCE_URL="${SOURCE_URL:-}"
SOURCE_SHA256="${SOURCE_SHA256:-}"
SOURCE_TARBALL="${SOURCE_URL##*/}"

# The pinned Rawhide SRPM supplies Fedora's packaging; SOURCE_URL can replace its
# Mesa source for prereleases. Packages target the fedora:44 runtime ABI.
DIST=".fc44.armada"
SUBPKGS="mesa-filesystem mesa-libgbm mesa-dri-drivers mesa-vulkan-drivers mesa-libGL mesa-libEGL"

export CCACHE_DIR="${CCACHE_DIR:-/ccache}"
export CCACHE_MAXSIZE=2G
mkdir -p "${CCACHE_DIR}"

rm -rf out
mkdir -p out

export HOME=/tmp
dnf -y install rpm-build rpmdevtools koji 'dnf-command(builddep)' ccache curl
# Mesa 26.3 needs the Venus protocol headers, which on Fedora 44 are only in
# updates-testing so far, so builddep can't find them.
dnf -y install --enablerepo=updates-testing venus-protocol-devel
export PATH=/usr/lib64/ccache:$PATH CC=gcc CXX=g++
ccache -z
rpmdev-setuptree
cat >/etc/rpm/macros.armada <<EOF
%_buildhost armada-builder
%packager Armada
%vendor Armada
EOF
cd /tmp
koji download-build --arch=src "${SRPM_NVR}"
rpm -i "${SRPM_NVR}.src.rpm"
SPEC=$HOME/rpmbuild/SPECS/mesa.spec

sed -i "s/^Version:.*/Version:        ${MESA_VER}/" "$SPEC"
sed -i 's/^Release:.*%autorelease.*/Release:        1%{?dist}/' "$SPEC"
sed -i '/^%autochangelog/d' "$SPEC"

if [ -n "${SOURCE_URL}" ]; then
    [ -n "${SOURCE_SHA256}" ] || { echo 'ERROR: SOURCE_SHA256 is required with SOURCE_URL'; exit 1; }
    curl --fail --location --retry 3 "${SOURCE_URL}" \
        --output "$HOME/rpmbuild/SOURCES/${SOURCE_TARBALL}"
    printf '%s  %s\n' "${SOURCE_SHA256}" \
        "$HOME/rpmbuild/SOURCES/${SOURCE_TARBALL}" | \
        sha256sum --check --status --strict
fi

LAST=$(grep -nE '^(Patch|Source)[0-9]*:' "$SPEC" | tail -1 | cut -d: -f1)
[ -n "$LAST" ] || { echo 'ERROR: no Source/Patch line to anchor the patch on'; exit 1; }
n=9000
for patch in /work/patches/*.patch; do
    n=$((n + 1))
    cp "$patch" $HOME/rpmbuild/SOURCES/
    sed -i "${LAST}a Patch${n}:       ${patch##*/}" "$SPEC"
    LAST=$((LAST + 1))
done
# Use %conf when available in fedora mesa.spec so %meson picks up CFLAGS/CXXFLAGS;
# fall back to %build otherwise.
ARMADA_MESA_OPT="${ARMADA_MARCH} -O3 -fno-semantic-interposition -Wp,-U_GLIBCXX_ASSERTIONS -fno-stack-protector -fno-stack-clash-protection -mbranch-protection=none"
ARMADA_MESA_LD="-Wl,-O2,--as-needed,-z,pack-relative-relocs"
sed -i 's/^%global with_libunwind[[:space:]].*/%global with_libunwind 0/' "$SPEC"
sed -i 's/^%global with_lmsensors[[:space:]].*/%global with_lmsensors 0/' "$SPEC"
sed -i 's/^%bcond_without valgrind$/%bcond_with valgrind/' "$SPEC"
if grep -q '^%conf$' "$SPEC"; then
    sed -i "/^%conf$/i %undefine _include_frame_pointers" "$SPEC"
    sed -i "/^%conf$/i %global build_cflags %{build_cflags} ${ARMADA_MESA_OPT}" "$SPEC"
    sed -i "/^%conf$/i %global build_cxxflags %{build_cxxflags} ${ARMADA_MESA_OPT}" "$SPEC"
    sed -i "/^%conf$/i %global build_ldflags %{build_ldflags} ${ARMADA_MESA_LD}" "$SPEC"
else
    sed -i "/^%build$/i %undefine _include_frame_pointers" "$SPEC"
    sed -i "/^%build$/i %global build_cflags %{build_cflags} ${ARMADA_MESA_OPT}" "$SPEC"
    sed -i "/^%build$/i %global build_cxxflags %{build_cxxflags} ${ARMADA_MESA_OPT}" "$SPEC"
    sed -i "/^%build$/i %global build_ldflags %{build_ldflags} ${ARMADA_MESA_LD}" "$SPEC"
fi

# Armada only runs on Qualcomm Adreno GPUs; keep Turnip and Lavapipe only so
# Vulkan apps do not probe unused desktop/ARM ICDs and builds stay lean.
grep -qE '^%global vulkan_drivers ' "$SPEC" \
    || { echo 'ERROR: vulkan_drivers macro not found in mesa.spec'; exit 1; }
sed -i 's/^%global vulkan_drivers .*/%global vulkan_drivers freedreno,swrast/' "$SPEC"
grep -Fxq '%global vulkan_drivers freedreno,swrast' "$SPEC"

# Dropping microsoft-experimental from vulkan_drivers stops building spirv2dxil
# and libspirv_to_dxil, which %files dxil-devel expects when with_d3d12 is set.
grep -qE '^%global with_d3d12[[:space:]]' "$SPEC" \
    || { echo 'ERROR: with_d3d12 macro not found in mesa.spec'; exit 1; }
sed -i '/^%global with_d3d12[[:space:]]/d' "$SPEC"
! grep -qE '^%global with_d3d12[[:space:]]' "$SPEC"

grep -Fxq '%files vulkan-drivers' "$SPEC" \
    || { echo 'ERROR: %files vulkan-drivers section not found in mesa.spec'; exit 1; }
awk '
    /^%files vulkan-drivers$/ {
        print
        print "%if 0%{?with_nvk}"
        print "%license LICENSE.dependencies"
        print "%if 0%{?vendor_nvk_crates}"
        print "%license cargo-vendor.txt"
        print "%endif"
        print "%endif"
        print "%{_libdir}/libvulkan_lvp.so"
        print "%{_datadir}/vulkan/icd.d/lvp_icd.*.json"
        print "%{_datadir}/drirc.d/00-lavapipe-defaults.conf"
        print "%{_libdir}/libVkLayer_MESA_device_select.so"
        print "%{_datadir}/vulkan/implicit_layer.d/VkLayer_MESA_device_select.json"
        print "%{_libdir}/libvulkan_freedreno.so"
        print "%{_datadir}/vulkan/icd.d/freedreno_icd.*.json"
        print "%{_datadir}/drirc.d/00-turnip-defaults.conf"
        print ""
        skip = 1
        next
    }
    skip && /^%(files|changelog)/ { skip = 0 }
    !skip { print }
' "$SPEC" > "${SPEC}.tmp"
mv "${SPEC}.tmp" "$SPEC"
grep -Fxq '%{_libdir}/libvulkan_freedreno.so' "$SPEC"
grep -Fxq '%{_libdir}/libvulkan_lvp.so' "$SPEC"
! grep -q 'libvulkan_radeon\.so' "$SPEC" \
    || { echo 'ERROR: unused Vulkan ICD entries remained in mesa.spec'; exit 1; }

# two-pass: %generate_buildrequires emits a nosrc; install its BRs then build for real
dnf -y builddep "$SPEC"
rpmspec -P "$SPEC" >/tmp/mesa.spec.expanded
grep -Fq -- "${ARMADA_MARCH} -O3" /tmp/mesa.spec.expanded
rm -f /tmp/mesa.spec.expanded

# The SRPM adds the spec's own patches and options. No compiler version: it changes unprompted.
TOOLCHAIN_ID="${BUILDER_IMAGE} ${ARMADA_MESA_OPT} ${ARMADA_MESA_LD}"
stable_source=$(/work/turnip-build-id.sh source "${SRPM_NVR}" "${SOURCE_SHA256}" /work/patches/*.patch)
stable_id=$(/work/turnip-build-id.sh aarch64 "${TOOLCHAIN_ID}" "${stable_source}")
sed -i "/^%meson \\\\$/a \\  -Dtu-build-id=${stable_id} -Db_ndebug=true -Dperfetto=false -Dshader-cache-max-size=8G \\\\" "$SPEC"
grep -q -- "-Dtu-build-id=${stable_id}" "$SPEC"
rpmbuild -bb --define "dist ${DIST}" "$SPEC" || true
NOSRC=$(find "$HOME/rpmbuild/SRPMS" -maxdepth 1 -type f \
    -name "mesa-${MESA_VER}-*${DIST}.buildreqs.nosrc.rpm" -print -quit)
[ -n "$NOSRC" ] && dnf -y builddep "$NOSRC"
rpmbuild -bb --define "dist ${DIST}" "$SPEC"
ccache -s

for p in ${SUBPKGS}; do
    cp $HOME/rpmbuild/RPMS/*/${p}-${MESA_VER}-*${DIST}.*.rpm /work/out/
done

# Flatpak apps see only the GL.host extension (out/flatpak-gl, mounted at
# FLATPAK_GL_PREFIX), so the image hard-links out/turnip into it as turnip/.
FLATPAK_GL_PREFIX=/usr/lib/aarch64-linux-gnu/GL/host
FLATPAK_TURNIP_DIR=${FLATPAK_GL_PREFIX}/turnip
build_ids="${stable_id}"
source /work/turnip-flatpak.sh
build_turnip() {
    local id=$1 src=$2 source_id=$3 out=/work/out/turnip/$1 variant_id lib icd
    variant_id=$(/work/turnip-build-id.sh aarch64 "${TOOLCHAIN_ID} -O3 ${turnip_meson[*]}" "${source_id}")
    build_ids+=$'\n'"${variant_id}"
    CFLAGS="${FLATPAK_CFLAGS}" CXXFLAGS="${FLATPAK_CFLAGS}" LDFLAGS="${ARMADA_MESA_LD}" \
        meson setup "$src/build" "$src" "${turnip_meson[@]}" -Dtu-build-id="${variant_id}"
    ninja -C "$src/build"
    lib=$src/build/src/freedreno/vulkan/libvulkan_freedreno.so
    icd=$src/build/src/freedreno/vulkan/freedreno_icd.aarch64.json
    check_flatpak_portable "$lib"
    install -D -m 0755 "$lib" "$out/aarch64/libvulkan_freedreno.so"
    write_icd "$icd" "${FLATPAK_TURNIP_DIR}/${id}/aarch64/libvulkan_freedreno.so" "$out/flatpak.aarch64.json"
}
write_icd() {  # <meson's manifest> <library path> <output>
    sed -E "s|\"library_path\": *\"[^\"]*\"|\"library_path\": \"$2\"|" "$1" >"$3"
    grep -q "\"$2\"" "$3"
}
# Flatpak build of stable: the RPM's source and Armada patches, without its host-only deps.
stable_src=/tmp/turnip-stable
rm -rf "$stable_src"
mkdir -p "$stable_src"
tar xf "$HOME/rpmbuild/SOURCES/${SOURCE_TARBALL:-mesa-${MESA_VER}.tar.xz}" -C "$stable_src" --strip-components=1
for patch in /work/patches/*.patch; do
    patch -d "$stable_src" -p1 --fuzz=0 --forward --no-backup-if-mismatch <"$patch"
done
build_turnip stable "$stable_src" "${stable_source}"
printf '{"label": "Stable", "version": "%s"}\n' "${MESA_VER}" >/work/out/turnip/stable/variant.json

# freedreno GL/EGL/gbm for Flatpak apps (Flathub's Mesa lacks Armada's patches and gives
# the A722 llvmpipe), in the GL.host extension.
# Runs after stable's Turnip: the VERSION edit below would change that build.
gl_build=/tmp/flatpak-gl-build
gl_destdir=/tmp/flatpak-gl-root
rm -rf "$gl_build" "$gl_destdir"
# libgallium-<ver>-armada.so and the "armada" glvnd vendor keep it apart from GL.default's Mesa.
sed -i '1s/$/-armada/' "$stable_src/VERSION"
# Flatpak may reuse an ld.so cache made before a Mesa bump, which lacks the new libgallium
# name, so set an absolute rpath. $ORIGIN won't work: gbm loads its backend through a
# symlink in the merged GL/lib/gbm.
CFLAGS="${FLATPAK_CFLAGS}" CXXFLAGS="${FLATPAK_CFLAGS}" LDFLAGS="-Wl,-rpath,${FLATPAK_GL_PREFIX}/lib ${ARMADA_MESA_LD}" \
    meson setup "$gl_build" "$stable_src" --buildtype release --prefix "${FLATPAK_GL_PREFIX}" --libdir lib \
    -Db_ndebug=true -Dgallium-drivers=freedreno,zink -Dvulkan-drivers= -Dfreedreno-kmds=msm \
    -Dplatforms=x11,wayland -Dglx=dri -Degl=enabled -Dgbm=enabled -Dglvnd=enabled \
    -Dglvnd-vendor-name=armada -Dgles1=disabled -Dgles2=enabled -Dllvm=disabled \
    -Ddisplay-info=disabled -Dspirv-tools=disabled -Dvideo-codecs= -Dlmsensors=disabled \
    -Dvalgrind=disabled -Dlibunwind=disabled -Dxlib-lease=disabled -Dgallium-va=disabled \
    -Dgallium-extra-hud=false -Dteflon=false -Dperfetto=false -Dshader-cache-max-size=8G
ninja -C "$gl_build"
DESTDIR="$gl_destdir" ninja -C "$gl_build" install
gl_root=${gl_destdir}${FLATPAK_GL_PREFIX}
gl_out=/work/out/flatpak-gl
mkdir -p "$gl_out/lib/gbm" "$gl_out/glvnd/egl_vendor.d" "$gl_out/share"
cp -a "$gl_root"/lib/libEGL_armada.so.0* "$gl_root"/lib/libGLX_armada.so.0* \
    "$gl_root"/lib/libgallium-*-armada.so "$gl_out/lib/"
# The runtime's libgbm tries <kernel driver>_gbm.so before GL.default's dri_gbm.so,
# so the backend alone (not libgbm) takes msm devices.
install -m 0755 "$gl_root/lib/gbm/dri_gbm.so" "$gl_out/lib/gbm/msm_gbm.so"
# glvnd tries EGL vendors in file name order: Armada first, then GL.default's 50_mesa.
# Full path: Flatpak's ld.so cache misses GL.host changes.
sed -E "s|\"library_path\" *: *\"[^\"]*\"|\"library_path\" : \"${FLATPAK_GL_PREFIX}/lib/libEGL_armada.so.0\"|" \
    "$gl_root/share/glvnd/egl_vendor.d/50_armada.json" >"$gl_out/glvnd/egl_vendor.d/10_armada.json"
grep -q "\"${FLATPAK_GL_PREFIX}/lib/libEGL_armada.so.0\"" "$gl_out/glvnd/egl_vendor.d/10_armada.json"
# Takes the runtime's Turnip manifest's place in Flatpak's merged vulkan/icd.d.
install -D -m 0644 /work/out/turnip/stable/flatpak.aarch64.json \
    "$gl_out/vulkan/icd.d/freedreno_icd.aarch64.json"
cp -a "$gl_root/share/drirc.d" "$gl_out/share/"
check_flatpak_portable "$gl_out"/lib/*.so.0.0.0 "$gl_out"/lib/libgallium-*-armada.so "$gl_out/lib/gbm/msm_gbm.so"

# Two drivers sharing an identity would share a shader cache.
[ -z "$(sort <<<"${build_ids}" | uniq -d)" ]
