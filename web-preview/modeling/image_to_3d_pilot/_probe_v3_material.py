"""Print material and image details from the scaled v3 blend."""
import bpy

bpy.ops.wm.open_mainfile(
    filepath=r"c:\Users\DELL\Documents\dent\dent-preview-physical-rock-web\web-preview\modeling\image_to_3d_pilot\candidates\tripo\Dent_TripoStudio_V3_TEXTURED_SCALED.blend"
)
for mat in bpy.data.materials:
    print("MAT", mat.name, "nodes", bool(mat.use_nodes))
    if not mat.use_nodes:
        continue
    for node in mat.node_tree.nodes:
        extra = ""
        if node.type == "TEX_IMAGE" and node.image:
            extra = f" image={node.image.name} size={tuple(node.image.size)} proj={node.projection}"
        print(" NODE", node.type, node.name, extra)
    for link in mat.node_tree.links:
        print(" LINK", link.from_node.name, link.from_socket.name, "->", link.to_node.name, link.to_socket.name)
print("UV", [uv.name for obj in bpy.data.objects if obj.type == "MESH" for uv in obj.data.uv_layers])
print("MESH", [(o.name, len(o.data.vertices), len(o.data.polygons)) for o in bpy.data.objects if o.type == "MESH"])
