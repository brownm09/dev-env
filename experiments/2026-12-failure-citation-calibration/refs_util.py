import re
REF = re.compile(r"(?:https://github\.com/([\w.-]+/[\w.-]+)/(?:issues|pull)/(\d+))|(?:\b([\w.-]+/[\w.-]+)#(\d+))|(?:(?<![\w/&])#(\d+))")
