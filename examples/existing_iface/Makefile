REPO_NAME = existing_iface_repo
BUILD_DIR = build
JSONS = kpm_spec.json kpm_dataflow.json
IPCORE_SOURCES = sources/manager.sv sources/subordinator.sv sources/axi4lite.sv

generate: $(BUILD_DIR)/src/existing_iface_example.sv

repo: $(REPO_NAME)

build:
	mkdir build

clean:
	rm -rf build

$(REPO_NAME): $(IPCORE_SOURCES)
	- rm -r $(REPO_NAME)
	topwrap repo init $(REPO_NAME) $(REPO_NAME)
	topwrap repo parse $(REPO_NAME) $(IPCORE_SOURCES) --frontend systemverilog -e skip

$(BUILD_DIR)/src/existing_iface_example.sv: project.yaml $(REPO_NAME) | build
	topwrap generate --verilog -t $(BUILD_DIR) $<

$(JSONS): project.yaml $(REPO_NAME)
	topwrap --repo ${REPO_NAME} generate --specification --diagram -t . $<

.PHONY: generate repo
