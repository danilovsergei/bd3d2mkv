CC ?= gcc
CFLAGS ?= -std=c11 -O2 -Wall -Wextra -Werror -Wpedantic
ASAN_FLAGS := -std=c11 -O1 -g -Wall -Wextra -Werror -Wpedantic -fsanitize=address,undefined -fno-omit-frame-pointer

BIN_DIR := bin
PIPE_BIN := $(BIN_DIR)/m2ts_mvc_pipe
PIPE_ASAN_BIN := $(BIN_DIR)/m2ts_mvc_pipe_asan
CHECK_BIN := $(BIN_DIR)/c_checks

EDGE264_DIR := third_party/edge264-mvc
EDGE264_REPO := https://github.com/jens-duttke/edge264-mvc.git
EDGE264_COMMIT := 825f8a5aa5995ed9f7889404ea0803ebe776bd68
EDGE264_BIN := $(EDGE264_DIR)/edge264mvc_test

.PHONY: all check decoder clean

all: $(PIPE_BIN)

$(BIN_DIR):
	mkdir -p $(BIN_DIR)

$(PIPE_BIN): csrc/m2ts_mvc_core.c csrc/m2ts_mvc_core.h csrc/m2ts_mvc_pipe.c | $(BIN_DIR)
	$(CC) $(CFLAGS) -Icsrc -o $(PIPE_BIN) csrc/m2ts_mvc_core.c csrc/m2ts_mvc_pipe.c

$(PIPE_ASAN_BIN): csrc/m2ts_mvc_core.c csrc/m2ts_mvc_core.h csrc/m2ts_mvc_pipe.c | $(BIN_DIR)
	$(CC) $(ASAN_FLAGS) -Icsrc -o $(PIPE_ASAN_BIN) csrc/m2ts_mvc_core.c csrc/m2ts_mvc_pipe.c

$(CHECK_BIN): csrc/m2ts_mvc_core.c csrc/m2ts_mvc_core.h tests/c/test_m2ts_mvc_pipe.c | $(BIN_DIR)
	$(CC) $(ASAN_FLAGS) -Icsrc -o $(CHECK_BIN) csrc/m2ts_mvc_core.c tests/c/test_m2ts_mvc_pipe.c

check: $(PIPE_BIN) $(PIPE_ASAN_BIN) $(CHECK_BIN)
	./$(CHECK_BIN)
	@set -e; \
	./$(PIPE_ASAN_BIN) only_one.m2ts >/dev/null 2>&1 && exit 1 || test $$? -eq 2; \
	./$(PIPE_ASAN_BIN) /nonexistent/base.m2ts /nonexistent/dep.m2ts >/dev/null 2>&1 && exit 1 || test $$? -eq 1; \
	./$(PIPE_ASAN_BIN) /dev/null /dev/null >/dev/null 2>&1 && exit 1 || test $$? -eq 1

decoder:
	@set -e; \
	if [ ! -d "$(EDGE264_DIR)/.git" ]; then \
		mkdir -p third_party; \
		git clone --no-checkout "$(EDGE264_REPO)" "$(EDGE264_DIR)"; \
	fi; \
	rebuild=0; \
	if [ "$$(git -C "$(EDGE264_DIR)" rev-parse HEAD)" != "$(EDGE264_COMMIT)" ]; then \
		git -C "$(EDGE264_DIR)" fetch --depth 1 origin "$(EDGE264_COMMIT)" && \
		git -C "$(EDGE264_DIR)" checkout --detach "$(EDGE264_COMMIT)" && \
		rebuild=1; \
	elif [ ! -f "$(EDGE264_DIR)/Makefile" ]; then \
		git -C "$(EDGE264_DIR)" checkout --detach "$(EDGE264_COMMIT)" && \
		rebuild=1; \
	fi; \
	if [ "$$rebuild" = "1" ] || [ ! -x "$(EDGE264_BIN)" ]; then \
		$(MAKE) -C "$(EDGE264_DIR)"; \
	fi

clean:
	@for p in $(PIPE_BIN) $(PIPE_ASAN_BIN) $(CHECK_BIN); do \
		if [ -e "$$p" ]; then rm "$$p"; fi; \
	done
	@if [ -d "$(BIN_DIR)" ]; then rmdir "$(BIN_DIR)" 2>/dev/null || true; fi
