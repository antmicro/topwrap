# Copyright (c) 2026 Antmicro <www.antmicro.com>
# SPDX-License-Identifier: Apache-2.0

JSONS = kpm_spec.json kpm_dataflow.json

all: $(JSONS)

$(JSONS):
	topwrap generate --specification --diagram -t . project.yaml

clean:
	rm -f $(JSONS)

.PHONY: all clean
