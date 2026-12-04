# pairwise-exif-orientation

## 领域

应用开发

## 主题

图片方向与缩略图一致

## 说明

方向按统一读取、画布按旋转交换、保存按清除标记。

## 目录

- `mobile/__init__.py`
- `mobile/exiforient.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_exiforient.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
