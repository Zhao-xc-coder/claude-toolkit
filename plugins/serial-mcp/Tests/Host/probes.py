"""只在第二次独立执行中为 Python 语句插入命中标识。分支由未插桩源码另测。"""

import ast
import importlib.util
from pathlib import Path


class Mark(ast.NodeTransformer):
    """同一行的复合头和子语句各有自己的 ID，装饰器属于相应定义。"""

    def __init__(self, path):
        self.path = path
        self.nodes = {}
        self.scope = []

    def visit(self, node):
        """@brief 插在语句之前。文档字符串及编译器指令不是运行时业务语句。"""
        if not isinstance(node, ast.stmt):
            return super().visit(node)
        if (
            (
                isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            )
            or isinstance(node, (ast.Global, ast.Nonlocal))
            or (isinstance(node, ast.ImportFrom) and node.module == "__future__")
        ):
            return node
        key = f"{node.lineno}:{node.col_offset}:{type(node).__name__}"
        is_scope = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        if is_scope:
            self.scope.append(node.name)
        self.nodes[key] = ".".join(self.scope)
        result = super().visit(node)
        if is_scope:
            self.scope.pop()
        mark = ast.Expr(ast.Call(ast.Name("_mark_statement", ast.Load()), [ast.Constant(key)], []))
        return [ast.copy_location(mark, node), result]


class Statements:
    """导入钩子只替换自研文件的内存编译过程，未被导入的代码保留在分母。"""

    def __init__(self):
        self.programs = {}
        self.index = {}
        self.hits = {}
        for root, prefix in [(Path("src/serial_mcp"), "serial_mcp"), (Path("tools"), "tools")]:
            for path in sorted(root.glob("*.py")):
                module = prefix if path.stem == "__init__" else prefix + "." + path.stem
                tree = ast.parse(path.read_text(encoding="utf8"))
                markers = Mark(path)
                program = ast.fix_missing_locations(markers.visit(tree))
                self.programs[module] = (path.resolve(), compile(program, str(path.resolve()), "exec"))
                self.index[path.as_posix()] = markers.nodes
                self.hits[path.as_posix()] = set()

    def find_spec(self, fullname, path=None, target=None):
        if fullname in self.programs:
            file, _ = self.programs[fullname]
            return importlib.util.spec_from_file_location(
                fullname,
                file,
                loader=self,
                submodule_search_locations=[str(file.parent)] if file.name == "__init__.py" else None,
            )
        return None

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        file, program = self.programs[module.__name__]
        key = file.relative_to(Path.cwd()).as_posix()
        module._mark_statement = self.hits[key].add
        exec(program, vars(module))  # noqa: S102 仅执行本地自研模块经 AST 插桩的代码对象

    def report(self):
        """@brief 每个键给出文件内行号、列号、语句类别、所属函数与实际命中位。"""
        return {
            file: {key: [scope, int(key in self.hits[file])] for key, scope in nodes.items()}
            for file, nodes in self.index.items()
        }
