#!/usr/bin/env bash
# Download every input of the paper experiments into $DATA (default /home/user/dl). No API key, no cost.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
DATA=${DATA:-/home/user/dl}
mkdir -p "$DATA" && cd "$DATA"
git clone https://github.com/ucisharadlab/SALUS && git -C SALUS checkout f92b31eb3ebec436dc080923d2b4558f68a61e10
git clone https://github.com/uiuc-kang-lab/text_to_sql_benchmarks && git -C text_to_sql_benchmarks checkout fe766045c55b6875a43b30e9ac7683df5582f8cf
git clone https://github.com/bird-bench/mini_dev && git -C mini_dev checkout 1c49a375e76c471e218564da3f4617513d33e371
curl -L -o dev.zip https://bird-bench.oss-cn-beijing.aliyuncs.com/dev.zip
unzip -q dev.zip -d bird && (cd bird/dev_20240627 && unzip -q dev_databases.zip)
# BIRD Mini-Dev "complete package" (the Drive link given on the November 2025 dataset card); only used for sensitivity checks
mkdir -p nov && cd nov
id=13VLWIwpw5E3d5DUkMvzw7hvHE67a4XkG
uuid=$(curl -sL "https://drive.usercontent.google.com/download?id=$id&export=download" | grep -o 'name="uuid" value="[^"]*"' | cut -d'"' -f4)
curl -L -o bird_dev_complete.zip "https://drive.usercontent.google.com/download?id=$id&export=download&confirm=t&uuid=$uuid"
unzip -q bird_dev_complete.zip 'minidev/MINIDEV/*'
cd "$DATA" && sha256sum -c "$HERE/SHA256SUMS"
