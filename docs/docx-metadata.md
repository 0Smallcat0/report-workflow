# DOCX creator metadata

`front_matter.author` sets the DOCX creator independently of the printed
`author_block`. Otherwise the renderer extracts a trailing Chinese name after
a student ID; if that pattern is absent, it retains the full author block.
Traditional Chinese reports use `zh-TW` as the East Asian proofing language.
