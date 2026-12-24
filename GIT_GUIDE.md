# zongkong Git 使用与版本回滚速查

本目录已初始化为 Git 仓库，主分支为 `main`。源码、模板和 `library/` 资产已纳入版本管理；`config.json`、`jobs/`、`out/`、`data/`、`logs/` 等本机配置与运行产物已被 `.gitignore` 排除，**回滚代码不会删除这些本地产物和配置**。

## 1. 日常改代码：先提交，留好“后悔药”

每次开始大改前、或一个功能跑通后，执行：

```powershell
cd C:\Users\MECHREVO\Desktop\yingshihouqi\zongkong

# 查看改了哪些文件
git status

# 提交全部代码改动并写一句说明（说明尽量写清楚改了什么）
git add .
git commit -m "说明这次改动：例如 调整混合素材回退逻辑"

# 如果已关联 GitHub 远程仓库，推送到云端备份
git push
```

建议给重要稳定版本打标签（标签比 commit 编号好记）：

```powershell
git tag -a v1.0-stable -m "首条流水线稳定跑通"
git push origin v1.0-stable   # 推送标签到 GitHub（未关联远程时跳过）
```

## 2. 查看历史版本

```powershell
# 一行一个版本，看最近 15 条
git log --oneline -15

# 看某个文件改了什么
git diff -- zk/某个文件.py

# 查看某个历史提交的具体改动（把 a1b2c3d 换成真实提交号）
git show a1b2c3d
```

## 3. 代码写错了：按场景回滚（三种方式）

### 场景 A：改了还没 commit，想放弃某个文件的修改

```powershell
# 放弃单个文件未提交的修改（恢复到最后一次 commit）
git restore zk/xxx.py

# 放弃全部未提交修改（慎用，未提交的新代码会丢；新增未 add 的文件不会被删）
git restore .
```

> 如果误 `git add` 了但还没 commit，只想撤销“暂存”而不丢代码：`git restore --staged .`

### 场景 B：已经 commit 了，想安全退回到之前某个版本（推荐，不改写历史）

用 `revert` 生成一个“反向提交”来抵消错误，历史完整保留，适合已经 push 到 GitHub 的情况：

```powershell
# 先找到目标提交号，例如 c3d4e5f
git log --oneline -15

# 回退到 c3d4e5f 之后的状态：逐个撤销它之后的提交（把旧到新依次 revert）
git revert 要撤销的提交号

# 如果只想撤销单独某一次坏提交：
git revert 坏提交的编号
```

### 场景 C：本地还没 push（或确定不要后面的提交了），直接硬回退到指定版本

```powershell
# 把代码直接退回到指定提交（后面所有提交的代码改动都会被覆盖）
git reset --hard 目标版本提交号

# 退回到上一个版本（例如 HEAD~1 表示后退 1 步，HEAD~3 表示后退 3 步）
git reset --hard HEAD~1
```

> **安全绳**：执行 `reset --hard` 之前，如果担心还想找回，先打个备份分支：
> ```powershell
> git branch backup-before-reset
> git reset --hard 目标版本提交号
> ```
> 之后想找回被 reset 掉的提交，可执行 `git reflog` 找到它的编号，再 `git reset --hard 编号`。
>
> 若硬回退后该提交已经 push 到 GitHub，需要强制覆盖远程：`git push --force-with-lease`（仅限个人仓库，团队协作慎用）。

### 场景 D：只想临时看看旧版本长什么样，不动现在的代码

```powershell
# 切到某个历史提交查看
git checkout 目标版本提交号

# 看完切回 main 最新代码
git switch main
```

## 4. 关联 GitHub 仓库并推送（首次做一次）

前提：在 GitHub 网页上新建一个**空仓库**（不要勾选自动生成 README，避免首次 push 冲突），例如 `https://github.com/你的用户名/zongkong.git`。

```powershell
cd C:\Users\MECHREVO\Desktop\yingshihouqi\zongkong

# 关联远程仓库（如果提示 remote origin already exists，改用：git remote set-url origin 地址）
git remote add origin https://github.com/你的用户名/zongkong.git

# 首次推送（会弹出 GitHub 登录授权窗口，按提示登录即可）
git push -u origin main
```

之后日常只需 `git push` 即可同步到 GitHub。
