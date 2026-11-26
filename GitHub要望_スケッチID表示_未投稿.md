# Title

Sketch: show curve and point ids (l12, a1, p8…) in the viewport while editing

# Body

## What

An option, while a sketch is being edited, to draw each entity's id next to it in the viewport:

- curves at their midpoint: `l12`, `a1`, `c1`
- points next to the point: `p8` (optionally the aliases such as `l5.end`, `c1.center`)

Toggled by a command (e.g. `view.sketch_ids {on?, points?}`) so it can be bound to a shortcut and set from the control port / MCP.

## Why

The ids are what every `sketch.*` command, `sketch.inspect` and the selection reply use, but nothing on screen shows them. When a person and an agent fix constraints together, the person says "constrain this line" and the agent has to work out which id it is; the only way today is to click each curve and read the selection. Seeing `l16` and `l17` on the lines would make that exchange direct.

## Nice to have

- construction curves and linked (projected, `fixed`) curves drawn in their own style
- the selected entities' ids highlighted
- labels thinned or nudged when they would overlap; point ids optional
- curves that are not fully constrained marked

## What I tried

Plugins can't do this in 0.49.0: there is no viewport drawing interface yet (plugin-runtime.md lists `viewport` as a later capability). As a workaround I run a separate transparent, click-through window over the app that polls `sketch.inspect` and projects anchors with `ui.worldToScreen` (about 30 Hz). It works, but labels can overlap the ribbon and floating panels, lag slightly while orbiting, and need the window and DPI to be tracked by hand. A built-in option, or a plugin `viewport` interface for camera-following labels, would remove all of that.

Possibly related: #116 (Sketcher UX improvements).

SolidCraft 0.49.0, Windows 11.
