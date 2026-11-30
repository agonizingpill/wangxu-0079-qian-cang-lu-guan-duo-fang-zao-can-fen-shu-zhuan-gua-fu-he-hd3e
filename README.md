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
