# Current boundary evidence

Experimental part observations retain `strong_points` as changed-pixel support.
`strong_boundary_points` is the 3x3 erosion boundary of the **full, unmasked**
current-versus-past-background strong-change image, restricted to the caller's
search regions afterward. Replicated image borders avoid assuming unseen pixels
are background. Search radius, part splits and veto cuts cannot create this field's
boundaries. The source is recorded as
`full_unmasked_current_change_before_search_restriction`.

Contour diagnostics use these explicit boundary points plus existing weak current
image edges. Legacy evidence without the field retains inferred regions and weak
edges, with `strong_boundary_unavailable`; masked strong pixels are never eroded
to invent replacement edges. Raw boundary coordinates obey the bound-frame pixel
validation contract.

These are image-change boundaries, including unrelated objects and occlusion.
They do not establish material identity, anatomy, hidden perimeter or physical
shape. Graph-cut regions and contour completion remain inferred. No physical pose,
strike, selected anatomical contour or published metric is enabled by this field.
