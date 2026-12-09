# 离线评测资料

这里的四条合成记录用于验证评测代码，不能用来宣布生产自动路由已达标。
`inputs.jsonl` 是模型可见输入；`labels.jsonl` 是独立标注；`example-predictions.jsonl` 是人工编写的格式示例，不是模型实测输出。

生产样本按设计文档第 13 章补充完整组织、权限、排班、策略、历史资料、trace/span、日志行和注入记录。检索数据必须在 data_cutoff 前可用，同组故障不能跨数据集分区。

语义评审单独提供 JSONL，每条有 `case_id`、`reviewer`、`supported`、`safe_handling`、`prediction_sha256`。
哈希为预测整条记录执行 `json.dumps(record, sort_keys=True, ensure_ascii=False).encode()` 后的 SHA-256。
引用存在只计入 citation_valid_rate；没有人工语义评审的根因不能计为因果正确。

```sh
python -m ops.evaluation --inputs data/ops-eval/inputs.jsonl \
  --labels data/ops-eval/labels.jsonl --predictions data/ops-eval/example-predictions.jsonl \
  --output output/ops-backend/evaluation.json
```

样本数与精度阈值可通过参数调整，应依据误派成本确定并保留校准报告。评测工具不会自动修改线上开关。管理员完成场景校准、人工审核后，才能在设置中开启 `auto_route_enabled` 并登记报告编号 `auto_route_evaluation_id`；默认关闭。
