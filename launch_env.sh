#!/usr/bin/env bash

export OMP_NUM_THREADS=1
export MKL_NUM_THREADS=1
export NUMEXPR_NUM_THREADS=1
export OPENBLAS_NUM_THREADS=1
export VECLIB_MAXIMUM_THREADS=1

# models get lower priority than ui
# - ui is ~5ms
# - modeld is 20ms
# - DM is 10ms
# in order to run ui at 60fps (16.67ms), we need to allow
# it to preempt the model workloads. we have enough
# headroom for this until ui is moved to the CPU.
export QCOM_PRIORITY=12

AGNOS_MANIFEST_PATH=""
agnos_model=""
if [ -r /sys/firmware/devicetree/base/model ]; then
  agnos_model="$(tr -d '\000\r\n' < /sys/firmware/devicetree/base/model | tr '[:upper:]' '[:lower:]')"
fi
if [ "${agnos_model#comma }" = "mici" ]; then
  # Use the stock comma four AGNOS version and its matching manifest together.
  export AGNOS_VERSION="19.9"
  AGNOS_MANIFEST_PATH="openpilot/system/hardware/comma/agnos.json"
elif [ -z "$AGNOS_VERSION" ]; then
  export AGNOS_VERSION="19.8-carrot-bt1"
fi
unset agnos_model

export STAGING_ROOT="/data/safe_staging"
