"""数据源：国家法律法规数据库（flk）、国家行政法规库（xzfg）、国家规章库（gov）、国务院公报（gongbao）、维基文库（wikisource）。"""
from .base import Provider
from .flk import FlkQuery, NationalLawDatabaseProvider
from .gongbao import GazetteProvider
from .gov import GovRegulationDatabaseProvider
from .wikisource import WikisourceProvider
from .xzfg import AdministrativeRegulationDatabaseProvider

__all__ = ["AdministrativeRegulationDatabaseProvider", "FlkQuery", "GazetteProvider", "GovRegulationDatabaseProvider",
           "NationalLawDatabaseProvider", "Provider", "WikisourceProvider"]
