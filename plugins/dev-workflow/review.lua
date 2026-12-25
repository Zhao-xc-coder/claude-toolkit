-- 将原稿中的 HTML 当作文字或示例代码，避免改变评审页结构。
function RawBlock(block)
  if block.format == "html" then
    return pandoc.CodeBlock(block.text)
  end
end

function RawInline(span)
  if span.format == "html" then
    return pandoc.Str(span.text)
  end
end
