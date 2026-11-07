"""教师域：班级管理、学情分析、错题报表、教学建议、IAE 确认队列。

铁律①：本域对学生工作区（``data/users/<uid>/``）严格只读 —— 所有读取
必须经过 :mod:`deeptutor.edu.teacher.workspace_data_service`（三道防线）。
"""
