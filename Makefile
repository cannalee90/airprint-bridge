CFLAGS = -std=c2x -Wall -Wextra -Werror -O2
FRAMEWORKS = -framework CoreGraphics -framework ImageIO -framework CoreFoundation
PYTHON = /usr/bin/python3

.PHONY: all test check
all: build/render build/announce

build/%: %.c
	mkdir -p build
	$(CC) $(CFLAGS) $< -o $@ -lcups $(FRAMEWORKS)

check: all
	$(CC) $(CFLAGS) -fsyntax-only *.c
	$(CC) $(CFLAGS) --analyze -Xanalyzer -analyzer-output=text *.c
	$(PYTHON) -m compileall -q *.py

test: all build/fixture
	$(PYTHON) -m unittest -v
