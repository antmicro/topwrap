# Copyright (c) 2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

IPCORE_SOURCES = sources/mem.v sources/VexRiscv.v sources/crg.v sources/wb_uart.v
JSONS = kpm_spec.json kpm_dataflow.json
REPO_NAME := my_repo

all: upload

build:
	mkdir build

$(REPO_NAME): $(IPCORE_SOURCES)
	#FIXME: When ran in CI and without overwrite flag repo is still over written
	@if [ ! -d "$(REPO_NAME)" ]; then \
		topwrap repo init ${REPO_NAME} ${REPO_NAME}; \
		topwrap repo parse ${REPO_NAME} ${IPCORE_SOURCES} --inference; \
	fi

build/src/simple_soc.sv: project.yaml $(REPO_NAME) | build
	topwrap --repo ${REPO_NAME} generate --verilog --fusesoc -t build $<

$(JSONS): $(REPO_NAME)
	topwrap --repo ${REPO_NAME} generate --specification --diagram -t . project.yaml

generate: build/src/simple_soc.sv

clean:
	rm -rf build
	rm -f $(JSONS)

.PHONY: all generate clean
