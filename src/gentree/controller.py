"""Application controller: owns the document and drives the single pipeline.

Pipeline (see CLAUDE.md): ``Command.execute -> TreeModel.changed ->
LayoutEngine.compute -> TreeScene.sync -> AutosaveService.request_save``.
Implemented incrementally from M4 onward.
"""
