#!/bin/bash

set -e

echo "=================================="
echo "1. C++ LIKWID unit tests"
echo "=================================="

g++ -std=c++17 -Wall -Wextra -Werror \
    -I src/xbatd/src \
    src/xbatd/tests/likwid_units.cpp \
    -o /tmp/xbat-likwid-units-test

/tmp/xbat-likwid-units-test


echo "=================================="
echo "2. Python metric unit tests"
echo "=================================="

PYTHONPATH=src python3 -m unittest discover \
    -s src/tests \
    -p 'test_metric_units.py' \
    -v


echo "=================================="
echo "3. Frontend measurement unit tests"
echo "=================================="

node --experimental-strip-types --test \
    src/ui/tests/measurementUnits.test.mjs


echo "=================================="
echo "All tests passed!"
echo "=================================="