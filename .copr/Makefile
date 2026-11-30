# Source RPM for Fedora COPR (SCM source, "make srpm" method). COPR runs:
#   make -f .copr/Makefile srpm outdir=<dir> spec=<file>
# The spec= argument is ignored: the spec is always rpm/cos-config.spec.
# It builds only from a commit carrying the release tag v<Version> of that
# spec, so no other commit can be published under a released version number.

top := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))..)
specfile := $(top)/rpm/cos-config.spec
out := $(abspath $(outdir))

# COPR runs this as root in a throwaway chroot, on a clone owned by another
# user, hence safe.directory '*'.
srpm:
	dnf -y install git-core rpm-build
	git config --global --add safe.directory '*'
	set -e; \
	version=$$(rpmspec -q --srpm --qf '%{version}\n' '$(specfile)'); \
	tags=$$(git -C '$(top)' tag --points-at HEAD); \
	if ! printf '%s\n' "$$tags" | grep -qx "v$$version"; then \
	    echo "HEAD is not tagged v$$version (tags here: $$(echo $$tags)); not building" >&2; \
	    exit 1; \
	fi; \
	mkdir -p '$(out)'; \
	git -C '$(top)' archive --format=tar.gz --prefix="capivaraos-config-$$version/" \
	    -o "$(out)/cos-config-$$version.tar.gz" HEAD; \
	rpmbuild -bs --define '_sourcedir $(out)' --define '_srcrpmdir $(out)' '$(specfile)'

.PHONY: srpm
