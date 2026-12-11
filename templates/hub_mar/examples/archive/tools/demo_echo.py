"""演示工具，将收到的参数原样输出为 JSON 列表。"""

import json
import sys


if __name__ == "__main__":
    print(json.dumps(sys.argv[1:], ensure_ascii=False))
