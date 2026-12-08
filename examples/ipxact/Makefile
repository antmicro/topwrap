# Copyright (c) 2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

JSONS = kpm_spec.json kpm_dataflow.json
REPO = my_repo
SOURCES = $(wildcard sources/*.xml)

all: $(JSONS)

repo: $(REPO)

$(REPO): $(SOURCES)
	if [ ! -d "$@" ]; then \
		topwrap repo init $@ $@; \
		topwrap repo parse $@ $^; \
	fi
	touch $(REPO)

$(JSONS): $(REPO)
	topwrap generate --specification --diagram -t . project.yaml

generate: $(REPO)
	topwrap generate --verilog project.yaml

clean:
	rm -f $(JSONS)
	rm -rf $(REPO)

.PHONY: all clean repo generate
