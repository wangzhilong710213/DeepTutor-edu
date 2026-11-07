"""教育扩展包（教师域 + 家长域 + IAE 学科归因引擎）。

本包是 DeepTutor 多用户体系之上的**扩展层**，遵守三条铁律：

1. 只读学生工作区 ``data/users/<uid>/``（教师域/家长域全部只读访问）；
2. 所有学情数据必须携带 IAE 标签（subject_id + confidence + method）；
3. 家长推送复用 ``deeptutor/partners/`` 的 channel adapter。

本包不修改 ``deeptutor/`` 下任何现有子包的代码，只新增。
"""
