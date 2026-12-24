"""数据库连接的唯一入口：engine 与 Session 工厂都在这里，别的层不许再 create_async_engine。

连接串只从环境变量读（平台注入），代码与仓库里都不写主机/口令；未注入时 engine/Session 为
None，服务层按「未配置」给业务错误，而不是猜一个本地地址假装能连。
"""
import os

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

DATABASE_URL = os.environ.get("DATABASE_URL", "")
engine = create_async_engine(DATABASE_URL) if DATABASE_URL else None
Session = async_sessionmaker(engine, expire_on_commit=False) if engine else None
