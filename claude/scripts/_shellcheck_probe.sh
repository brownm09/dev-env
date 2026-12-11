#!/usr/bin/env bash
# Purpose: temporary probe for dev-env#1062; proves the CI shellcheck gate fails on an error-severity finding. Reverted in the next commit.
for arg in $@; do
  echo "$arg"
done
