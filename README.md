# 签仓 · 旅馆多房早餐份数转挂与复核

湾萍旅馆会接待分房入住的演出队。前台四人原用 `剧班早餐分房登记.csv`，餐厅另写实领份数。提前退房的预留容易浪费，手工补份会跨住单或重复挂出，预估也可能被当作实到。签仓将餐时、住房分配、实际核销和独立份数转挂连在一起。示例只处理非货币早餐份数。

## 启动

```bash
cp .env.example .env
docker compose up -d --build --wait
docker compose exec -T backend python -m scripts.seed_demo
docker compose port gateway 80
```

五服务使用 Nginx、FastAPI、worker、PostgreSQL、Redis。网关端口与后端及数据库端口见 `.env.example`，API 定义为 `/openapi.json`。本地安装后端依赖并配置 `PROJECT_ID`、`DATABASE_URL`、`REDIS_URL`、`JWT_SECRET`，启动 `uvicorn main:app` 和 `python -m core.queue_worker`。业务代码和 SQL 位于 backend 的 domain 与 migrations。seed 保留旧团和两房、16 份历史合成住单统计。MIT License。

`admin / admin-wangxu-demo` 开团账与独立签份数，`operator / operator-wangxu-demo` 记录退房、就餐核销和无到场见证，`viewer / viewer-wangxu-demo` 查阅。通过 `/auth/login` 登录并附 JWT Bearer。

## 晨班示例

1. 06:50 登记旅馆剧班早上 07:00 到 09:30 用餐，08:30 为确认未到场时点。
2. 07:00 把 201 房三份、203 房一份入原住单，各有容量。
3. 07:30 根据计划退房时间，从历史同团规模和时段估计未到场概率。
4. 08:10 前台记 201 早退的实际凭证；截止前仍不能转用。
5. 08:35 确认 201 未有早餐核销，将两个份数拟转本团 203，排除其他团。
6. 08:45 主管独立复算原份、实领、收进及挂出后签认。
7. 09:00 203 按新授权核销实际份数，201 的同类转挂不能重复。

小团、较大团和早退、常规退出历史枚举定义于 `forecast.py` 和历史迁移。全量历史生成 Beta 先验；完整匹配组以权重 1、单维相符以 0.25 更新参数，后验均值为预估。实际权限由同住团、仍在服务、已过截止、处于未核销并早退等证据决定。接受者容量和实领逐事务扣计。

## 分组权重换版与撤版

分组权重不再写死在代码里，按版本登记（`040_forecast_versions.sql`、`forecast_versions.py`）。三个权重分别是完整匹配组、单维相符、完全不相符的历史住单对本房预估的更新力度；现用版是种子里的 `1 / 0.25 / 0`。

1. 主管挑一批历史住单留验：`POST /forecast/trials` 带 `holdout`（住单编码列表）与 `weights`（新版权重），或带 `candidates`（恰好两版权重，第一版可就是现用版）。两版都用**剩下**的住单拟合，留验住单不进入任何一版的拟合；四类房间（小团/大团 × 早退/常规）各自算候选版与现用版在**同一批**留验住单上的均方误差。
2. 留验标准：四类里只要有一类缺样（没有留验住单，或剩下用于拟合的该类住单为空），或某一类的候选均方误差（按留验房间逐间算预测概率与 0/1 实到的平方差均值）高于当时现用版，这一版就不通过，`candidates[].metrics.blockers` 列出原因。试算随时可开，失败的试算也留档，接口照常返回两版比对结果。
3. 上线：`POST /forecast/trials/{code}/activate`（可取 `{"candidate": 1}`；不带时取第一版**不是现用版**且通过门槛的）。换版时按**提交时**的现用版重算一遍门槛（试算之后现用版若已变，仍以当时的留验住单重新比对），单事务内旧版转 `superseded`、候选升 `active`、`active_forecast_version` 指向新版。已上线的试算重试返回首次结果，不重复换版。
4. 估算单只认现用版：`POST /rooms/{code}/forecast` 排队，worker 执行时把当时现用版固化在 `room_forecasts.version_id`；试算期间（候选未上线）照常接单，仍按现用版算。
5. 新转挂只认现用版的估算：`POST /rooms/{code}/transfers` 要求所引估算来自**当时现用版**，否则 409 要求重算；签认只要求估算所属版本**未被撤版**，换版本身不会让已经开好的待签单失效。撤版后待签单里的该版估算才失效（见第 6 条）。
6. 撤版：`POST /forecast/versions/{id}/withdraw`（`reason` 可选）把现用版置 `withdrawn`，并恢复它当初替换掉的那一版（`parent_version`）。待签转挂单里属于该撤版的估算随之失效：`GET /transfers/stale` 列出要重估的单，`GET /transfers/{code}` 带 `needs_reestimate`；重算后可用 `POST /transfers/{code}/reestimate` 换绑，或在签认请求里带 `forecast_id` 直接换新，再 `POST /transfers/{code}/sign`。已签转挂与已核销份数不受影响，照常核销。
7. 撤版与签认在同一事务里以现用版行锁排队，先提交的一方生效：签认先提交则保留原估算签出，撤版先提交则签认因估算已失效被拒。撤版重试返回首次结果（`replayed`），不会把现用版再往回退一次。若要把两者作为一次提交，用 `POST /withdrawals`（body 带 `version_id`、`reason`、`transfer_code`，可带 `forecast_id`）：撤版作为这次提交的前置动作先完成，签认在保存点内执行，被拒时只在响应 `action` 里标注，撤版仍保留。

