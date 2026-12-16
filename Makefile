# SPDX-License-Identifier: AGPL-3.0-or-later
.DEFAULT_GOAL := build
.PHONY: build check install uninstall test

build:
	@bash native/build.sh $(if $(filter 1,$(OFFLINE)),--offline)

check:
	@bash native/build.sh --check
	@/usr/bin/python3 -IB scripts/install.py check

install: build
	@/usr/bin/python3 -IB scripts/install.py install

uninstall:
	@/usr/bin/python3 -IB scripts/install.py uninstall

test:
	@set -e; for suite in settings confirm preflight models public_gpu business1 permission interruptions portal; do \
		/usr/bin/python3 -B tests/test_$$suite.py; \
	done
	@if command -v dbus-run-session >/dev/null; then /usr/bin/python3 -B tests/test_tray.py; fi
	@if test -x app/bin/pbs-wlan; then /usr/bin/python3 -B tests/test_install.py; fi
