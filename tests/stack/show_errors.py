"""Prints the failed steps of the last n8n runs. Usage: show_errors.py database.sqlite"""
import re
import sqlite3
import sys

db = sqlite3.connect(sys.argv[1])
for id_, status, name, data in db.execute(
        "select e.id, e.status, w.name, d.data from execution_entity e "
        "join execution_data d on d.executionId = e.id left join workflow_entity w on w.id = e.workflowId "
        "order by e.id desc limit 12"):
    print(id_, status, name, sorted(set(re.findall(r'"(?:message|description)":"(?!\d+")([^"]{3,200})', data))
                                    | set(re.findall(r'"([^"]*(?:rror|refused|ailed|nvalid|timeout)[^"]{0,160})"', data)))[:12])
