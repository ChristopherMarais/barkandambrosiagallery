"""
Authoritative entomological glossary for bark & ambrosia beetle (Scolytinae / Platypodinae) morphology.

Definitions synthesize standard published entomological terminology from Harris (1979),
Nichols (1989, Torre-Bueno Glossary of Entomology), Wood (1982), Hulcr & Atkinson's
Bark Beetle Genera of the United States glossary, and the Coleoptera Anatomy Ontology (COLAO).

Kept free of Django imports so it can be loaded quickly and cached in-process.
"""
import functools
import re

# Core body regions shown directly in the Morphology terms guide modal.
MORPH_BODY_TERMS = (
    ("Body", "Overall silhouette, colour, proportions, and general habitus of the adult beetle."),
    ("Head", "Anterior capsule bearing the eyes, antennae, frons, epistoma, and mouthparts; often partly concealed beneath the pronotum in dorsal view."),
    ("Frons", "Front face of the head between the eyes and above the mouthparts; frequently shows diagnostic sculpture, punctures, impressions, or sex-specific setae."),
    ("Epistoma", "Lower anterior margin of the head directly above the mandibles; may be smooth, notched, emarginate, or bear a median tooth or brush of setae."),
    ("Eye", "Compound eye on the side of the head; may be entire, emarginate (notched), or completely divided into upper and lower halves."),
    ("Antenna", "Segmented feeler made of the basal scape, middle funicle (counted by segment number), and expanded apical club (often marked with sutures)."),
    ("Pronotum", "Dorsal shield covering the thorax; typically divided into a roughened anterior slope (often with asperities), a raised summit, and a smoother or punctate disc."),
    ("Scutellum", "Small triangular or rounded plate at the dorsal midline where the bases of the elytra meet the pronotum."),
    ("Elytra", "Hardened forewings covering the abdomen, divided into an upper disc with longitudinal puncture rows (striae), raised intervals (interstriae), and the central seam (suture)."),
    ("Elytral declivity", "Posterior sloping face of the elytra; its steepness (slope), curvature, impressed relief, and armature (spines, teeth, granules, or tubercles) are key identification features."),
    ("Abdomen / sternites", "Ventral abdominal segments beneath the elytra; their slope, profile, and sculpture help separate genera and species."),
    ("Legs / protibiae", "Walking and boring limbs; the fore-tibiae (protibiae) frequently bear socketed teeth or denticles along the outer margin."),
)

# Core trait attribute headings shown directly in the Morphology terms guide modal.
MORPH_ATTRIBUTE_TERMS = (
    ("Shape", "Overall outline or profile of a structure (such as cylindrical, stout, elongate, ovate, or convex)."),
    ("Colour", "Cuticular pigmentation of the body or a specific structure, ranging from yellowish-brown to dark brown or black."),
    ("Lustre", "Degree of surface sheen or light reflection, ranging from brightly shining and polished to dull or matte."),
    ("Sculpture / surface", "Micro-texture of the exoskeleton such as smooth, shining, reticulate, shagreened, rugose, or striate."),
    ("Punctation", "Size, depth, shape, and spacing of small pits (punctures) on the head, pronotum, or elytra."),
    ("Vestiture", "Surface covering of fine hairs (setae), bristles, or flattened scales, including their length, density, and arrangement."),
    ("Armature", "Raised projections such as tiny denticles, granules, tubercles, or larger spines along margins, pronotum, or declivity."),
    ("Slope & curvature", "Angle and contour of a surface (such as flat, convex, concave, steep, or gradually descending), especially on the frons and elytral declivity."),
    ("Relief", "Vertical contour of a surface — whether elevated, flat, grooved, or impressed (sulcate or concave)."),
    ("Ratio / proportions", "Relative length-to-width or part-to-part proportions used to quantify body or structure shape."),
)

# Detailed anatomical parts, subparts, and structural features: (display_term, definition, aliases).
MORPH_PART_TERMS = (
    # Head & mouthparts
    ("Vertex", "Top dorsal surface of the head situated behind the frons and between or behind the eyes.", ("vertices",)),
    ("Occiput", "Posterior dorsal region of the head capsule behind the vertex where the head joins the thorax.", ("occipital",)),
    ("Gena", "Side or cheek area of the head capsule lying below and behind each compound eye.", ("genae", "genal")),
    ("Postgena", "Rear portion of the cheek on the ventral-lateral side of the head behind the gena.", ("postgenae",)),
    ("Clypeus", "Plate at the lower front of the head between the frons and the labrum, fused with the epistoma in bark beetles.", ("clypeal",)),
    ("Labrum", "Upper lip plate hinged at the lower margin of the clypeus; reduced or concealed in most Scolytinae.", ()),
    ("Mandible", "One of the paired heavily sclerotized chewing jaws used to bore into bark or wood.", ("mandibles", "mandibular")),
    ("Maxilla", "One of the paired accessory mouthparts behind the mandibles that manipulate food and bear the maxillary palps.", ("maxillae", "maxillary")),
    ("Maxillary palp", "Segmented sensory appendage attached to each maxilla beside the mouth.", ("maxillary palps", "maxillary palpus", "maxillary palpi")),
    ("Labium", "Lower lip forming the ventral floor of the mouthparts, bearing the mentum and labial palps.", ("labial",)),
    ("Labial palp", "Segmented sensory appendage arising from the labium below the mouth.", ("labial palps", "labial palpus", "labial palpi")),
    ("Mentum", "Sclerotized ventral plate of the labium visible between the bases of the maxillae on the underside of the head.", ("mental",)),
    ("Submentum", "Basal plate of the labium lying immediately behind the mentum and ahead of the gula.", ()),
    ("Pregula", "Small triangular ventral plate on the underside of the head between the gular suture and the submentum.", ("pregular",)),
    ("Gula", "Ventral throat plate of the head capsule behind the submentum, fused into a single median gular suture in bark beetles.", ("gulae", "gular", "gular suture")),
    ("Rostrum", "Anterior snout-like prolongation of the head bearing the mouthparts at its tip, short or absent in most bark beetles.", ("rostra", "rostral")),
    ("Ocellus", "Simple single-lens eye; absent in adult bark and ambrosia beetles.", ("ocelli",)),
    ("Antennal scrobe", "Groove or recess on the side of the head or rostrum that receives the basal antennal scape at rest.", ("antennal scrobes", "scrobe", "scrobes")),
    # Antenna subparts
    ("Antennal scape", "Elongated basal segment of the antenna connecting the head capsule to the pedicel and funicle.", ("scape", "scapes")),
    ("Pedicel", "Second antennal segment immediately following the scape, forming the pivot joint of the funicle.", ("pedicels", "antennal pedicel")),
    ("Antennal funicle", "Middle chain of small segments between the scape and the club; its segment count is a key diagnostic character.", ("funicle", "funiculus", "funicular", "funicular segment")),
    ("Antennal club", "Expanded apical segments of the antenna, often flattened or obliquely truncate and marked with sensory sutures.", ("club", "antennal clubs")),
    # Thorax & pronotum subparts
    ("Thorax", "Middle body region bearing the pronotum dorsally and the legs and wings laterally and ventrally.", ("thoracic",)),
    ("Prothorax", "First thoracic segment, covered dorsally by the pronotum and bearing the forelegs.", ("prothoracic",)),
    ("Mesothorax", "Middle thoracic segment bearing the elytra, scutellum, and middle legs.", ("mesothoracic",)),
    ("Metathorax", "Hind thoracic segment bearing the membranous flight wings and hind legs.", ("metathoracic",)),
    ("Pronotal anterior margin", "Front edge of the pronotum overhanging the head, often armed with a row of serrations or asperities.", ("anterior margin of pronotum",)),
    ("Pronotal anterior slope", "Front sloping surface of the pronotum descending toward the head, usually roughened with rasp-like asperities.", ("anterior slope of pronotum", "pronotal slope")),
    ("Pronotal summit", "Highest dorsal point or transverse crest of the pronotum separating the anterior slope from the posterior disc.", ("summit", "summit of pronotum")),
    ("Pronotal disc", "Central to posterior dorsal surface of the pronotum behind the summit, typically smoother or punctate.", ("disc of pronotum",)),
    ("Pronotal posterior area", "Rear portion of the pronotum behind the summit extending back to the pronotal base.", ("pronotal posterior", "posterior area of pronotum")),
    ("Pronotal base", "Posterior edge of the pronotum adjoining the bases of the elytra and scutellum.", ("base of pronotum",)),
    ("Pronotal side", "Lateral flank or curved outer margin of the pronotum seen from above or the side.", ("pronotal sides", "pronotal lateral margin")),
    ("Prosternum", "Ventral plate of the prothorax lying beneath the head and ahead of the forecoxae.", ("prosternal",)),
    ("Prosternal process", "Posterior tongue- or ridge-like extension of the prosternum projecting between the forecoxae.", ("prosternal intercoxal process",)),
    ("Propleuron", "Lateral ventral plate on each side of the prothorax between the pronotum and prosternum.", ("propleura", "propleural")),
    ("Hypomeron", "Infolded lower lateral margin of the pronotum visible on the underside of the prothorax beside the forecoxae.", ("hypomera", "hypomeral", "pronotal hypomeron")),
    ("Mesosternum", "Ventral plate of the middle thoracic segment ahead of and between the middle coxae.", ("mesosternal", "mesoventrite")),
    ("Mesepisternum", "Anterior lateral plate of the mesothorax situated between the prothorax and metathorax.", ("mesepisterna", "mesanepisternum")),
    ("Mesepimeron", "Posterior lateral plate of the mesothorax adjoining the mesepisternum.", ("mesepimera",)),
    ("Metasternum", "Large ventral plate of the hind thorax between the middle and hind coxae.", ("metasternal", "metaventrite")),
    ("Metepisternum", "Elongate lateral plate on the side of the metathorax just below the lower edge of the elytron.", ("metepisterna", "metanepisternum")),
    ("Metepimeron", "Small posterior lateral plate of the metathorax behind the metepisternum.", ("metepimera",)),
    ("Postnotum", "Posterior dorsal sclerite of a wing-bearing thoracic segment supporting flight-muscle attachments.", ("postnota",)),
    ("Mycangium", "Specialized pocket, pit, or setal cavity in the exoskeleton of ambrosia and some bark beetles that transports symbiotic fungi.", ("mycangia", "mycangial")),
    # Elytra subparts
    ("Elytral base", "Anterior edge of the elytra meeting the pronotum and scutellum, often finely crenulate or raised.", ("base of elytra",)),
    ("Elytral disc", "Main dorsal upper surface of the elytra extending from the base back to the onset of the declivity.", ("disc of elytra", "disc")),
    ("Elytral apex", "Posterior tip where the two elytra meet at the rear end of the body.", ("elytral apices", "apex of elytra")),
    ("Elytral margin", "Outer lateral or apical rim of an elytron.", ("elytral margins", "declivital margin")),
    ("Elytral suture", "Midline seam where the inner edges of the left and right elytra meet along the back.", ("suture of elytra", "sutural")),
    ("Elytral epipleuron", "Deflexed lower lateral rim of an elytron tucked along the side of the thorax and abdomen.", ("epipleuron", "epipleura", "epipleural")),
    ("Elytral humeral angle", "Anterior outer shoulder corner of each elytron near its base.", ("humeral angle", "humeral angles", "humerus", "humeri", "humeral")),
    ("Striae", "Longitudinal rows of punctures or grooves running lengthwise along each elytron.", ("stria", "strial", "elytral stria", "elytral striae")),
    ("Interstriae", "Longitudinal intervals lying between adjacent striae on the elytra, numbered outward from the suture.", ("interstria", "interstrial", "elytral interstria", "elytral interstriae", "interstice", "interstices")),
    ("Suture", "Seam where two cuticular plates meet — either the midline join of the closed elytra or a sensory groove across the antennal club.", ("sutures", "club suture", "antennal suture")),
    # Legs
    ("Coxa", "Basal segment of a leg articulating inside a socket on the underside of the thorax.", ("coxae", "coxal")),
    ("Procoxa", "Basal segment (coxa) of the foreleg on the underside of the prothorax.", ("procoxae", "procoxal", "forecoxa")),
    ("Mesocoxa", "Basal segment (coxa) of the middle leg on the underside of the mesothorax.", ("mesocoxae", "mesocoxal", "midcoxa")),
    ("Metacoxa", "Basal segment (coxa) of the hind leg on the underside of the metathorax.", ("metacoxae", "metacoxal", "hindcoxa")),
    ("Trochanter", "Small pivot segment of the leg connecting the coxa to the femur.", ("trochanters",)),
    ("Femur", "Stout third segment of the leg between the trochanter and tibia.", ("femora", "femoral", "profemur", "mesofemur", "metafemur")),
    ("Tibia", "Fourth main segment of the leg between the femur and tarsus, often flattened and toothed externally for digging.", ("tibiae", "tibial")),
    ("Protibia", "Tibia of the foreleg; its outer margin typically bears diagnostic socketed teeth, denticles, or an apical uncus.", ("protibiae", "protibial", "foretibia")),
    ("Mesotibia", "Tibia of the middle leg.", ("mesotibiae", "mesotibial", "midtibia")),
    ("Metatibia", "Tibia of the hind leg.", ("metatibiae", "metatibial", "hindtibia")),
    ("Tarsus", "Terminal jointed foot of the leg attached to the tip of the tibia and ending in paired claws.", ("tarsi", "tarsal")),
    ("Tarsal segment", "One of the individual subsegments (tarsomeres) composing the tarsus; the third segment may be cylindrical or bilobed.", ("tarsal segments", "tarsomere", "tarsomeres")),
    ("Claw", "One of the paired curved hooks at the tip of the terminal tarsal segment used to grip bark or wood.", ("claws", "tarsal claw", "tarsal claws", "unguis")),
    # Wings, abdomen, genitalia, internal & specialized organs
    ("Wings", "Membranous hindwings folded beneath the elytra and used for dispersal flight.", ("wing", "hindwing", "hindwings")),
    ("Abdominal ventrite", "Externally visible ventral abdominal sternite (five visible ventrites in bark beetles).", ("abdominal ventrites", "ventrite", "ventrites")),
    ("Sternite", "Ventral plate of an abdominal segment on the underside of the beetle.", ("sternites", "abdominal sternite", "abdominal sternites")),
    ("Tergite", "Dorsal plate of an abdominal segment concealed beneath the elytra except sometimes the terminal tergite.", ("tergites", "abdominal tergite", "abdominal tergites")),
    ("Pygidium", "Last exposed or terminal dorsal abdominal tergite at the rear tip of the abdomen.", ("pygidial", "propygidium")),
    ("Stridulatory organ", "Paired file-and-scraper structure (often on the elytra, tergites, or vertex-pronotum) rubbed together to produce sound.", ("stridulatory", "stridulatory apparatus", "pars stridens", "plectrum")),
    ("Genitalia", "Internal reproductive structures of the male or female used to separate closely related species.", ("genital",)),
    ("Aedeagus", "Primary male copulatory organ comprising the median lobe (penis), internal sac, and surrounding tegmen.", ("aedeagal", "median lobe")),
    ("Tegmen", "Ring- or fork-shaped sclerotized collar surrounding the median lobe of the male aedeagus.", ("tegmina", "tegminal")),
    ("Spiculum gastrale", "Slender rod- or fork-shaped internal apodeme supporting the ninth abdominal sternite around the male aedeagus.", ()),
    ("Penis apodeme", "Paired anterior strut extending forward from the base of the male median lobe (penis) for muscle attachment.", ("penis apodemes", "median struts", "apodeme", "apodemes")),
    ("Endophallus", "Eversible membranous internal sac inside the male median lobe, often lined with diagnostic spines or sclerites.", ("endophallic", "internal sac")),
    ("Spermatheca", "Sclerotized internal receptacle in the female abdomen that stores sperm after mating; its curve and ducts can be diagnostic.", ("spermathecal",)),
    ("Ovipositor", "Tubular terminal abdominal structure in females used to place eggs in bark or wood galleries.", ()),
    ("Proventriculus", "Muscular chitinized grinding organ inside the foregut lined with species-specific rows of teeth and blades.", ("proventricular",)),
    ("Integument", "Outer body wall or exoskeleton (cuticle and epidermis) covering the insect.", ("cuticle", "cuticular")),
    ("Spiracle", "External breathing pore on the side of the thorax or abdomen opening into the tracheal system.", ("spiracles", "spiracular")),
    # Surface anatomical features frequently referenced in parts, aspects, or states
    ("Asperities", "Coarse, backward-pointing rasp-like bumps on the anterior slope of the pronotum used for gripping tunnel walls.", ("asperity",)),
    ("Carina", "Elevated, sharp longitudinal or transverse ridge or keel on the cuticle.", ("carinae",)),
    ("Sulcus", "Distinct, relatively deep furrow or groove in the cuticle.", ("sulci",)),
    ("Fovea", "Deep, well-defined pit or cavity with sharply marked edges.", ("foveae",)),
    ("Callus", "Rounded, hardened, slightly swollen cuticular prominence or thickening.", ("calli",)),
    ("Costae", "Prominent, rounded longitudinal ribs or elevated ridges running along a surface such as an elytron.", ("costa",)),
    ("Punctures", "Small impressed pits or pinprick-like indentations dotting the exoskeleton.", ("puncture",)),
    ("Median line", "Smooth, slightly raised, or impressed longitudinal stripe running down the center of the frons or pronotum.", ("midline",)),
    ("Denticles", "Minute tooth-like projections along the outer margin of the protibiae, epistoma, or declivity.", ("denticle",)),
    ("Tubercles", "Small rounded or conical bumps, frequently arranged in rows along elytral interstriae or the declivity.", ("tubercle",)),
    ("Granules", "Very small grain-like bumps roughening a cuticular surface.", ("granule",)),
    ("Spines", "Pointed, prominent projections, often paired along the margins of the elytral declivity.", ("spine",)),
    ("Setae", "Fine hair-like or bristle-like outgrowths on the cuticle; their shape, length, and density form the vestiture.", ("seta", "setal", "bristle", "bristles")),
    ("Scales", "Flattened, broadened setae forming dense or patchy vestiture on the pronotum or elytra.", ("scale",)),
    ("Uncus", "Hook-like or claw-like rigid apical process at the outer tip of a tibia, used for traction in galleries.", ("unci", "mucro")),
    ("Flange", "Projecting rim or lip-like shelf extending outward along a margin, especially at the elytral apex.", ("flanges", "apical flange")),
    ("Morphological comparison", "Relative comparison of one structure's size, width, or prominence against another part.", ("comparison",)),
)

# Descriptive character-state terms appearing inside Morphology trait chips: (display_term, definition, aliases).
MORPH_STATE_TERMS = (
    # Surface sculpturing & texture (Harris 1979; Torre-Bueno; Wood 1982)
    ("Punctate", "Marked with small impressed pits or pinprick-like indentations (punctures).", ("punctated",)),
    ("Reticulate", "Covered with a fine net-like mesh of shallow intersecting lines or micro-cells.", ("reticulated", "reticulation")),
    ("Granulate", "Roughened with minute, closely set grain-like bumps (granules).", ("granulated", "granulose", "granular")),
    ("Tuberculate", "Bearing small rounded or conical bumps (tubercles) raised above the surface.", ("tuberculated", "tuberculose")),
    ("Rugose", "Coarsely wrinkled with irregular raised ridges and furrows.", ("rugosity",)),
    ("Rugulose", "Finely or minutely wrinkled with delicate irregular micro-ridges.", ()),
    ("Striate", "Marked with parallel longitudinal impressed grooves or rows of punctures (striae).", ("striated",)),
    ("Asperate", "Roughened with coarse, sharp, file- or rasp-like points (asperities), typical of the anterior pronotum.", ("asperated",)),
    ("Sulcate", "Deeply furrowed or grooved longitudinally with one or more distinct channels (sulci).", ("sulcated",)),
    ("Foveate", "Pitted with deep, well-defined round or oval cavities (foveae).", ("foveated", "foveolate")),
    ("Scabrous", "Rough and raspy to the touch, covered with short irregular elevated points or scales.", ()),
    ("Coriaceous", "Having a tough, finely pebbled, leather-like surface micro-texture.", ()),
    ("Variolose", "Pitted with large, shallow, irregular pockmark-like depressions.", ()),
    ("Alutaceous", "Covered with very fine, dull, leather-like micro-cracks or tiny reticulations that soften the shine.", ()),
    ("Shagreened", "Covered with close-set, microscopic pebble-like roughness resembling fine sharkskin or grained leather.", ("shagreen",)),
    ("Microsculptured", "Bearing microscopic surface texture (such as fine reticulation or micro-granulation) visible at high magnification.", ("microsculpture",)),
    ("Impressed", "Sunken or indented below the surrounding surface level, forming a shallow depression or groove.", ()),
    ("Carinate", "Bearing an elevated, sharp, ridge-like keel (carina).", ("carinated",)),
    ("Costiform", "Formed like a prominent rounded longitudinal rib or costa.", ()),
    ("Costate", "Bearing raised longitudinal ribs (costae) separated by wider grooves.", ()),
    ("Keeled", "Raised along the midline into a sharp, boat-keel-like ridge.", ("keel",)),
    ("Plicate", "Folded or pleated into parallel ridge-like wrinkles.", ("plicated",)),
    ("Undulate", "Having a gently wavy surface or wavy margin.", ("undulated", "undulating")),
    ("Crenulate", "Bearing a series of small, rounded, scallop-like notches or teeth along a margin.", ("crenulated", "crenulations", "crenate")),
    ("Serrate", "Saw-toothed along an edge, with asymmetrical forward- or backward-angled teeth.", ("serrated", "serrations", "serrulate")),
    ("Dentate", "Toothed along a margin with outward-pointing, roughly symmetrical triangular projections.", ("dentated",)),
    ("Denticulate", "Armed with very small, fine tooth-like projections (denticles).", ("denticulated",)),
    ("Spinose", "Armed with prominent sharp, pointed spines.", ("spiny", "spiniform")),
    ("Mucronate", "Terminating abruptly in a short, sharp, rigid point or spine (mucro).", ()),
    ("Umbilicate", "Having a central raised boss or small pit within a larger depression, resembling a navel.", ("umbilicated",)),
    ("Umbonate", "Bearing a rounded central boss, knob, or umbo.", ()),
    ("Punctiform", "Shaped like a tiny pinpoint dot or minute circular puncture.", ()),
    ("Strigose", "Marked with fine, closely set scratch-like lines or slender longitudinal streaks.", ("strigulate", "strigate")),
    ("Aciculate", "Appearing finely scratched as if etched with the tip of a needle.", ()),
    ("Areolate", "Divided into small polygonal cells or spaces by fine raised lines.", ()),
    ("Verrucose", "Covered with irregular, rounded, wart-like bumps.", ()),
    ("Scrobiculate", "Uniformly covered with closely spaced, small rounded pits.", ()),
    ("Cancellate", "Marked with intersecting longitudinal and transverse ridges forming a lattice-like grid.", ("clathrate",)),
    ("Catenate", "Formed like links of a chain, with elongated raised dashes or pits connected end-to-end.", ()),
    ("Vulcanate", "Bearing crater-like raised tubercles or bumps with a small pit at the summit.", ()),
    ("Faceted", "Divided into small flat polygonal faces, such as the ommatidial lenses of a compound eye.", ()),
    ("Smooth", "Even and free of coarse bumps, ridges, wrinkles, or dense punctures.", ()),
    ("Shining", "Reflecting light brightly from a smooth, polished cuticular surface.", ("shiny", "polished", "lustrous", "glossy")),
    ("Dull", "Lacking gloss or bright sheen due to fine microsculpture or dense vestiture.", ("matte", "opaque", "subopaque")),
    ("Pruinose", "Covered with a fine, powdery, frosty or waxy bloom that softens surface colour.", ()),
    ("Opalescent", "Displaying a soft, milky or pearly play of reflected colour.", ()),
    ("Iridescent", "Showing shifting rainbow-like metallic hues depending on the viewing angle.", ()),
    ("Abraded", "Worn down or rubbed smooth by friction, often removing setae, scales, or tips of tubercles.", ()),
    ("Pitted", "Indented with distinct rounded holes or deep depressions.", ()),
    ("Grooved", "Cut by one or more narrow longitudinal channels.", ("channeled", "furrowed")),
    # Vestiture (setae, scales, density & posture)
    ("Pubescent", "Clothed in a covering of fine, short, soft hairs (setae).", ("pubescence",)),
    ("Setose", "Bearing distinct hairs or stiff bristles (setae).", ("setiferous", "setigerous")),
    ("Glabrous", "Smooth and hairless, lacking setae or scales.", ()),
    ("Scaly", "Covered with flattened, broadened, scale-like setae.", ()),
    ("Squamose", "Clothed with flat, scale-like setae (squamae), often short and broadened.", ("squamiform",)),
    ("Ciliate", "Fringed along a margin with a regular row of fine parallel hairs (cilia).", ()),
    ("Plumose", "Feather-like, with fine side branches radiating along the shaft of each seta.", ()),
    ("Pilose", "Covered with relatively long, soft, fine hairs.", ()),
    ("Hirsute", "Clothed with long, coarse, stiff, upright hairs.", ()),
    ("Hispid", "Bearing short, stiff, bristly, spine-like hairs.", ()),
    ("Tomentose", "Covered with dense, short, matted, velvety hairs.", ()),
    ("Villose", "Covered with dense, long, soft, somewhat wavy hairs.", ("villous",)),
    ("Barbate", "Bearded with a dense tuft or fringe of long hairs, especially on the frons or epistoma.", ()),
    ("Fimbriate", "Edged with a dense fringe of evenly spaced hairs or fine filaments.", ()),
    ("Pectinate", "Comb-like, with a row of closely set parallel teeth or branches along one side.", ()),
    ("Hairlike", "Long, very slender, and tapering like a fine hair.", ("capillary", "filiform")),
    ("Erect", "Standing upright, nearly perpendicular to the cuticular surface.", ("suberect", "semierect", "upright")),
    ("Recumbent", "Lying flat or nearly flat against the cuticular surface.", ("appressed", "decumbent")),
    ("Reclinate", "Leaning or sloping distinctly backward over the surface.", ()),
    ("Porrect", "Extending straight forward and projecting horizontally ahead of the body or head.", ()),
    ("Adnate", "Closely attached or fused along its length to an adjoining surface or structure.", ()),
    ("Tufted", "Grouped together into compact, brush-like clusters of setae.", ("penicillate",)),
    ("Sparse", "Thinly distributed, with wide bare spaces between setae, punctures, or granules.", ("sparsely",)),
    ("Dense", "Closely crowded together with minimal space between setae, punctures, or granules.", ("densely",)),
    # Arrangement, spacing & continuity
    ("Imbricate", "Overlapping regularly like roof shingles or fish scales.", ("imbricated",)),
    ("Confused", "Scattered irregularly without forming distinct longitudinal rows.", ()),
    ("Seriate", "Arranged in distinct, regular longitudinal rows.", ()),
    ("Uniseriate", "Arranged in a single neat longitudinal row (as of setae or granules on an interstria).", ()),
    ("Biseriate", "Arranged in two parallel longitudinal rows.", ()),
    ("Multiseriate", "Arranged in three or more parallel longitudinal rows.", ()),
    ("Concentric", "Forming nested curved arcs or rings around a shared center, as of pronotal asperities or club sutures.", ()),
    ("Confluent", "Running or merging together so adjacent punctures, granules, or markings coalesce.", ()),
    ("Contiguous", "Touching along their edges with no gap between adjacent structures (such as coxae or punctures).", ()),
    ("Staggered", "Alternating slightly left and right rather than forming a strictly straight line.", ()),
    ("Equidistant", "Separated by uniform, equal intervals along a row or margin.", ()),
    ("Interrupted", "Broken by a distinct gap rather than continuing without a break.", ()),
    ("Continuous", "Extending unbroken from start to finish without gaps.", ()),
    ("Obsolete", "Faint, effaced, or almost completely absent where a feature normally occurs.", ("evanescent", "effaced")),
    ("Vestigial", "Strongly reduced to a tiny non-functional remnant.", ("rudimentary",)),
    ("Distinct", "Clearly defined and easily distinguished from adjacent structures.", ()),
    ("Indistinct", "Weakly marked, blurred, or difficult to distinguish from surrounding sculpture.", ()),
    # Contour, slope, curvature & relief
    ("Convex", "Curved outward like the exterior of a dome or sphere.", ("biconvex",)),
    ("Concave", "Hollowed or curved inward like the interior of a bowl.", ()),
    ("Planoconvex", "Flat on one side and gently curved outward (convex) on the opposite side.", ("plano-convex",)),
    ("Planoconcave", "Flat on one side and curved inward (concave) on the opposite side.", ("plano-concave",)),
    ("Biconcave", "Hollowed inward (concave) on both opposing faces.", ()),
    ("Aplanate", "Markedly flattened into a plane surface.", ()),
    ("Flat", "Level and even, without noticeable convexity or depression.", ("flattened",)),
    ("Compressed", "Flattened from side to side (laterally), making the structure narrow in dorsal view.", ()),
    ("Depressed", "Flattened from top to bottom (dorsoventrally) or pressed down below the surrounding level.", ()),
    ("Excavated", "Deeply hollowed out into a broad, trough- or basin-like cavity (typical of many elytral declivities).", ("excavate",)),
    ("Retuse", "Having a broad, blunt, slightly notched or shallowly indented apex or slope.", ()),
    ("Gibbous", "Strongly humped, bulging, or swollen asymmetrically on one side.", ()),
    ("Pulvinate", "Swollen and softly rounded like a cushion or pillow.", ()),
    ("Inflated", "Noticeably puffed out or bladder-like in profile.", ("swollen", "tumescent")),
    ("Bulbous", "Swollen into a rounded, bulb-like shape.", ()),
    ("Steep", "Descending sharply at a near-vertical angle, especially on the elytral declivity.", ()),
    ("Gradual", "Sloping gently over a long distance rather than dropping sharply.", ()),
    ("Abrupt", "Changing angle or ending suddenly rather than tapering smoothly.", ()),
    ("Declivous", "Sloping downward posteriorly, as on the elytral declivity.", ()),
    ("Elevated", "Raised distinctly above the surrounding surface level.", ("raised",)),
    ("Arcuate", "Curved smoothly in a bow-like arc.", ("arcuated",)),
    ("Sinuate", "Wavy or S-curved along an edge or suture line.", ("sinuated", "bisinuate")),
    ("Procurved", "Curved forward (toward the apex or front), especially describing antennal club sutures.", ()),
    ("Recurved", "Curved backward (toward the base or rear), opposite of procurved.", ()),
    ("Reflexed", "Bent or turned sharply backward or outward away from the main axis.", ()),
    ("Inflexed", "Bent or curved inward toward the body midline or underside.", ()),
    ("Involute", "Rolled or curled tightly inward along the edges.", ()),
    ("Revolute", "Rolled or curled backward or outward along the margin.", ()),
    ("Deflexed", "Bent or angled distinctly downward.", ()),
    ("Explanate", "Spread out and flattened into a thin, shelf-like border along a margin.", ()),
    ("Produced", "Extended or drawn out distinctly beyond the normal contour.", ()),
    ("Protuberant", "Bulging or jutting outward prominently beyond the surrounding surface.", ("prominent", "projecting")),
    ("Invaginated", "Tucked or infolded inward into a pocket or pouch-like recess.", ()),
    ("Telescopic", "Having nested segments that slide inside one another like the tubes of a telescope (as in some antennal clubs).", ()),
    # Shapes, outlines, apices & branching
    ("Cylindrical", "Shaped like a uniform tube with nearly parallel sides and a circular cross-section.", ()),
    ("Stout", "Broad and thick-bodied relative to its length.", ()),
    ("Slender", "Narrow and thin relative to its length.", ()),
    ("Elongate", "Noticeably longer than wide, drawn out lengthwise.", ("elongated",)),
    ("Oblong", "Longer than wide with nearly parallel sides and rounded ends.", ()),
    ("Ellipsoid", "Shaped like a smooth three-dimensional ellipse, tapering evenly toward both ends.", ("elliptical", "elliptic")),
    ("Ovate", "Egg-shaped in outline, broader behind the middle and tapering toward the front.", ("oval", "obovate")),
    ("Quadrate", "Roughly square in outline, about as long as wide.", ("subquadrate",)),
    ("Rectangular", "Four-sided with right angles and opposite sides parallel, longer than wide.", ()),
    ("Trapezoid", "Four-sided with one pair of opposite edges parallel and the others converging.", ("trapezoidal",)),
    ("Rhomboidal", "Diamond-shaped, with four roughly equal sides and oblique angles.", ("rhomboid",)),
    ("Triangular", "Three-sided and tapering from a broad base to a narrowed apex.", ()),
    ("Conical", "Tapering evenly from a rounded base to a point like a cone.", ()),
    ("Obconical", "Shaped like an inverted cone, narrow at the base and widening toward the apex.", ()),
    ("Pyramidal", "Shaped like a pyramid with flat sloping faces meeting at a pointed apex.", ()),
    ("Globular", "Nearly spherical or ball-shaped.", ("globose", "spherical")),
    ("Subglobose", "Nearly spherical, slightly flattened or elongated from a true sphere.", ()),
    ("Fusiform", "Spindle-shaped, thickest near the middle and tapering smoothly toward both ends.", ()),
    ("Pyriform", "Pear-shaped, narrow at one end and broadly rounded toward the other.", ()),
    ("Spatulate", "Spoon- or spatula-shaped, narrow at the base and broadly flattened and rounded at the tip.", ()),
    ("Cuneate", "Wedge-shaped, wide at the tip and tapering cleanly to a narrow base.", ()),
    ("Cuneiform", "Wedge-shaped in three dimensions, tapering steadily toward one edge or end.", ()),
    ("Reniform", "Kidney-shaped in outline, with a curved outer edge and a shallow inner indentation (common in beetle eyes).", ()),
    ("Lunate", "Crescent- or half-moon-shaped.", ()),
    ("Cordate", "Heart-shaped, with two rounded lobes at the base tapering to a point.", ("obcordate",)),
    ("Hastate", "Spearhead-shaped, triangular with two outward-flaring basal lobes.", ()),
    ("Stellate", "Star-shaped, with multiple points or branches radiating from a center.", ()),
    ("Subulate", "Awl-shaped, slender and tapering gradually to a fine sharp point.", ()),
    ("Acicular", "Needle-shaped, very slender, stiff, and finely pointed.", ()),
    ("Claviform", "Club-shaped, gradually thickened toward the outer tip.", ("clavate",)),
    ("Capitate", "Abruptly enlarged at the tip into a distinct rounded head or knob (as in many scolytine antennae).", ()),
    ("Flabellate", "Fan-shaped, with flattened leaf-like projections spreading out like a folding fan.", ()),
    ("Lamellate", "Composed of thin, closely stacked, plate-like sheets or leaves.", ()),
    ("Laminate", "Flattened into a thin plate or blade-like sheet.", ()),
    ("Digitate", "Branched or divided into finger-like lobes or processes.", ("palmate",)),
    ("Geniculate", "Elbowed or sharply bent like a knee joint (as in weevil and bark beetle antennae).", ()),
    ("Annular", "Ring-shaped, encircling a structure in a closed band.", ()),
    ("Annulate", "Marked with or divided into ring-like bands or constrictions.", ("annulated",)),
    ("Septate", "Divided internally or across the surface by a thickened partition wall (septum), as in some antennal clubs.", ("aseptate",)),
    ("Triquetrous", "Triangular in cross-section with three sharp lengthwise angles or edges.", ()),
    ("Rostrate", "Prolonged forward into a beak- or snout-like rostrum.", ()),
    ("Mammiform", "Shaped like a smooth rounded dome with a small central nipple-like prominence.", ()),
    ("Acuminate", "Tapering smoothly into a long, sharp, drawn-out point.", ("acuminated",)),
    ("Acute", "Forming a sharp angle of less than 90 degrees or coming to a crisp point.", ()),
    ("Obtuse", "Blunt or forming a wide angle greater than 90 degrees.", ()),
    ("Truncate", "Ending squarely as if cut straight across.", ("truncated",)),
    ("Emarginate", "Notched or indented along a margin (for example, a notched eye or epistoma).", ("emarginated",)),
    ("Cleft", "Split or deeply divided partway down by a narrow V-shaped fissure.", ()),
    ("Incised", "Deeply and sharply cut into by narrow notches or slits.", ()),
    ("Lobed", "Divided into rounded projecting extensions (lobes).", ("bilobed", "trilobed")),
    ("Unifid", "Ending in a single undivided point or tip.", ()),
    ("Bifid", "Split or forked into two tips or prongs at the apex.", ("bifurcate",)),
    ("Trifid", "Split or divided into three distinct points or lobes.", ()),
    ("Multifid", "Divided or cleft into many narrow branches or tips.", ()),
    ("Trifurcate", "Forked into three diverging branches.", ()),
    ("Tridentate", "Armed with three distinct tooth-like points.", ("bidentate", "unidentate")),
    ("Bicuspid", "Ending in two distinct sharp points or cusps.", ()),
    ("Cuspidate", "Ending abruptly in a short, sharp, rigid point or cusp.", ()),
    ("Apiculate", "Tipped with a tiny, abrupt, flexible point.", ()),
    ("Attenuate", "Gradually narrowed and slenderized toward the tip or base.", ("tapering",)),
    ("Constricted", "Pinched or narrowed inward at a specific zone, such as behind the pronotal anterior margin.", ()),
    ("Marginate", "Edged with a distinct raised rim, bead, or sharp border line.", ("marginated", "bordered", "immarginate")),
    ("Entire", "Complete and unbroken along the edge, without notches, teeth, or divisions (as an undivided eye).", ()),
    ("Divided", "Completely split into two separate parts (such as a compound eye divided into upper and lower halves).", ("bipartite",)),
    ("Angulate", "Forming a distinct corner or angle rather than a smooth curve.", ()),
    # Orientation, direction & position
    ("Dorsal", "Located on or relating to the upper surface (back) of the beetle.", ()),
    ("Dorsad", "Directed or oriented upward toward the dorsal (upper) surface.", ()),
    ("Ventral", "Located on or relating to the lower surface (underside) of the beetle.", ("ventrad",)),
    ("Lateral", "Located on or directed toward the left or right side.", ()),
    ("Anterior", "Located toward the front (head end) of the beetle or structure.", ()),
    ("Posterior", "Located toward the rear (tail end) of the beetle or structure.", ()),
    ("Apical", "Located at or near the tip (apex) farthest from the point of attachment.", ()),
    ("Subapical", "Located just behind or immediately before the tip (apex).", ()),
    ("Basal", "Located at or near the base (point of attachment).", ("subbasal",)),
    ("Median", "Located along or close to the longitudinal midline.", ("medial",)),
    ("Marginal", "Located along the outer edge or rim of a structure.", ("submarginal",)),
    ("Distal", "Situated farther away from the body or point of attachment.", ()),
    ("Proximal", "Situated closer to the body or point of attachment.", ()),
    ("Transverse", "Running crosswise (side to side), or wider than long.", ()),
    ("Longitudinal", "Running lengthwise along the front-to-back axis of the body.", ()),
    ("Oblique", "Slanted at an angle, neither strictly lengthwise nor crosswise.", ()),
    ("Perpendicular", "Set at a right angle (90 degrees) to an adjoining surface or axis.", ()),
    ("Parallel", "Running side by side at a constant distance without converging or diverging.", ()),
    ("Divergent", "Spreading farther apart toward the tips or rear.", ()),
    ("Convergent", "Drawing closer together toward the tips or a common point.", ()),
    ("Separated", "Spaced apart by a visible gap (for example, widely separated forecoxae).", ("distant", "approximate")),
    # Cuticle composition, articulation, coloration & sexual dimorphism
    ("Corneous", "Hard, tough, and horn-like in consistency.", ()),
    ("Chitinized", "Hardened with chitin in the exoskeleton.", ("chitinised",)),
    ("Sclerotized", "Hardened and darkened by protein cross-linking in the cuticle to form rigid plates.", ("sclerotised",)),
    ("Membranous", "Thin, soft, flexible, and skin-like rather than rigid.", ()),
    ("Hyaline", "Clear, glassy, and transparent or nearly transparent.", ("translucent",)),
    ("Infuscate", "Darkened or smoky brownish-black, as if shaded with soot.", ("infuscated",)),
    ("Variegated", "Marked with patches, bands, or mottling of two or more contrasting colours.", ("mottled", "bicolored")),
    ("Testaceous", "Dull yellowish-brown to brick-yellow in colour.", ()),
    ("Ferruginous", "Rusty reddish-brown in colour.", ()),
    ("Castaneous", "Rich chestnut-brown in colour.", ()),
    ("Piceous", "Pitch-black or very dark glossy blackish-brown.", ()),
    ("Rufous", "Reddish or reddish-brown in colour.", ()),
    ("Fulvous", "Tawny yellowish-brown or dull amber-orange.", ()),
    ("Fuscous", "Dusky dark greyish-brown.", ()),
    ("Dimorphic", "Occurring in two distinct forms within the same species, most often differing between males and females.", ("sexually dimorphic",)),
    ("Socketed", "Inserted into a distinct basal ring or pit (socket), especially describing movable denticles on scolytine protibiae.", ()),
    ("Articulated", "Joined by a movable hinge or joint rather than rigidly fused.", ()),
    ("Connate", "Rigidly fused or united together so adjoining segments cannot move independently.", ("fused",)),
    ("Armed", "Bearing projections such as spines, teeth, denticles, granules, or tubercles.", ()),
    ("Unarmed", "Lacking spines, teeth, denticles, or prominent tubercles.", ()),
    ("Teneral", "Freshly emerged adult whose cuticle is still pale and not yet fully hardened.", ()),
)

# Published entomological glossaries and anatomy references credited in the dialog.
MORPH_GLOSSARY_SOURCES = (
    {
        "citation": "Harris, R. A. (1979). A glossary of surface sculpturing. Occasional Papers in Entomology 28, California Dept. of Food & Agriculture.",
        "url": "",
    },
    {
        "citation": "Nichols, S. W. (1989). The Torre-Bueno Glossary of Entomology. New York Entomological Society.",
        "url": "",
    },
    {
        "citation": "Wood, S. L. (1982). The Bark and Ambrosia Beetles of North and Central America (Coleoptera: Scolytidae). Great Basin Naturalist Memoirs 6.",
        "url": "",
    },
    {
        "citation": "Hulcr, J., Atkinson, T. H. et al. — Bark Beetle Genera of the United States (illustrated glossary).",
        "url": "https://idtools.org/tools/1025/index.php?page=105",
    },
    {
        "citation": "Atkinson, T. H. — Bark and Ambrosia Beetles of the World.",
        "url": "https://www.barkbeetles.info",
    },
    {
        "citation": "Coleoptera Anatomy Ontology (COLAO) — OBO Foundry.",
        "url": "https://obofoundry.org/ontology/colao",
    },
)

# Context pairs where a bare subpart aspect under a parent body part maps to the full anatomical entry.
_CONTEXT_PART_MAP = {
    ("pronotum", "anterior margin"): "pronotal anterior margin",
    ("pronotum", "anterior slope"): "pronotal anterior slope",
    ("pronotum", "summit"): "pronotal summit",
    ("pronotum", "disc"): "pronotal disc",
    ("pronotum", "posterior area"): "pronotal posterior area",
    ("pronotum", "base"): "pronotal base",
    ("pronotum", "side"): "pronotal side",
    ("pronotum", "sides"): "pronotal side",
    ("elytra", "apex"): "elytral apex",
    ("elytra", "base"): "elytral base",
    ("elytra", "disc"): "elytral disc",
    ("elytra", "epipleuron"): "elytral epipleuron",
    ("elytra", "humeral angle"): "elytral humeral angle",
    ("elytra", "margin"): "elytral margin",
    ("elytra", "suture"): "elytral suture",
    ("elytra", "declivity"): "elytral declivity",
    ("antenna", "club"): "antennal club",
    ("antenna", "funicle"): "antennal funicle",
    ("antenna", "scape"): "antennal scape",
    ("antenna", "scrobe"): "antennal scrobe",
    ("abdomen", "ventrite"): "abdominal ventrite",
    ("abdomen", "ventrites"): "abdominal ventrite",
}

_TOKEN_RE = re.compile(r"[a-z]+(?:-[a-z]+)*")
_PREFIXES = ("sub", "semi", "non", "pseudo")


def _norm_key(text):
    return " ".join((text or "").lower().replace("&", " ").replace("/", " ").split()).strip()


def _build_indexes():
    """Compile exact token/phrase lookup tables separated by category (state, part, attribute)."""
    by_phrase = {}  # normalized phrase -> (category, display_term, definition)
    max_words = 1

    def register(key, category, term, defn, *, overwrite=False):
        nonlocal max_words
        k = _norm_key(key)
        if not k:
            return
        if overwrite or k not in by_phrase:
            by_phrase[k] = (category, term, defn)
            max_words = max(max_words, len(k.split()))

    # 1. Detailed anatomical parts take priority for specific structures (e.g. Protibia over Legs / protibiae)
    for term, defn, aliases in MORPH_PART_TERMS:
        register(term, "part", term, defn, overwrite=True)
        for alias in aliases:
            register(alias, "part", term, defn)

    # 2. Core body terms
    for term, defn in MORPH_BODY_TERMS:
        register(term, "part", term, defn)
        for piece in re.split(r"[/&]", term):
            cleaned = piece.strip()
            if cleaned:
                register(cleaned, "part", term, defn)
    register("eyes", "part", "Eye", dict(MORPH_BODY_TERMS)["Eye"])
    register("antennae", "part", "Antenna", dict(MORPH_BODY_TERMS)["Antenna"])
    register("elytron", "part", "Elytra", dict(MORPH_BODY_TERMS)["Elytra"])
    register("leg", "part", "Legs / protibiae", dict(MORPH_BODY_TERMS)["Legs / protibiae"])

    # 3. Trait attributes
    for term, defn in MORPH_ATTRIBUTE_TERMS:
        register(term, "attribute", term, defn)
        for piece in re.split(r"[/&]", term):
            cleaned = piece.strip()
            if cleaned:
                register(cleaned, "attribute", term, defn)
    register("color", "attribute", "Colour", dict(MORPH_ATTRIBUTE_TERMS)["Colour"])
    register("luster", "attribute", "Lustre", dict(MORPH_ATTRIBUTE_TERMS)["Lustre"])
    register("proportions", "attribute", "Ratio / proportions", dict(MORPH_ATTRIBUTE_TERMS)["Ratio / proportions"])

    # 4. Character-state terms (priority for descriptive adjectives/states when scanning labels)
    state_by_phrase = {}
    for term, defn, aliases in MORPH_STATE_TERMS:
        for key in (term, *aliases):
            k = _norm_key(key)
            if not k:
                continue
            state_by_phrase.setdefault(k, ("state", term, defn))
            # Also register hyphenless compound (e.g. "plano-convex" -> "planoconvex")
            if "-" in k:
                state_by_phrase.setdefault(k.replace("-", ""), ("state", term, defn))
                state_by_phrase.setdefault(k.replace("-", " "), ("state", term, defn))
            if k not in by_phrase:
                by_phrase[k] = ("state", term, defn)
            max_words = max(max_words, len(k.split()))

    return by_phrase, state_by_phrase, max_words


_ALL_INDEX, _STATE_INDEX, _MAX_NGRAM = _build_indexes()


def _spelling_variants(word):
    """Yield safe morphological/spelling variants of a single lowercase word (exact lookup only)."""
    yield word
    if "-" in word:
        yield word.replace("-", "")
    if word.endswith("ised"):
        yield word[:-4] + "ized"
    elif word.endswith("ising"):
        yield word[:-5] + "izing"
    if word == "color":
        yield "colour"
    elif word == "luster":
        yield "lustre"
    # Participial/adjectival -ated -> -ate (serrated -> serrate, punctated -> punctate)
    if len(word) > 5 and word.endswith("ated"):
        yield word[:-1]
    # Adverbial -ly forms (rugosely -> rugose, obliquely -> oblique, sparsely -> sparse, apically -> apical)
    if len(word) > 5 and word.endswith("ly"):
        yield word[:-2]
        if word.endswith("ally") and len(word) > 6:
            yield word[:-2]
            yield word[:-4] + "al"
    # English & Latin plurals
    if len(word) > 4 and word.endswith("ies"):
        yield word[:-3] + "y"
    if len(word) > 4 and word.endswith("es"):
        yield word[:-2]
        yield word[:-1]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us")):
        yield word[:-1]
    if len(word) > 4 and word.endswith("ae"):
        yield word[:-1]
    if len(word) > 4 and word.endswith("i"):
        yield word[:-1] + "us"
    if len(word) > 4 and word.endswith("a"):
        yield word[:-1] + "um"
        yield word[:-1] + "on"


def _lookup_token(word, *, prefer_state=False):
    """Resolve a single token against the compiled index, handling inflections and sub-/semi- prefixes."""
    primary = _STATE_INDEX if prefer_state else _ALL_INDEX
    secondary = _ALL_INDEX if prefer_state else _STATE_INDEX

    for idx in (primary, secondary):
        for cand in _spelling_variants(word):
            if cand in idx:
                return idx[cand]

    # Prefix stripping (e.g. "subretuse" -> "retuse", "subtuberculate" -> "tuberculate", "sub-cylindrical" -> "cylindrical")
    clean = word.replace("-", "")
    for prefix in _PREFIXES:
        if word.startswith(prefix + "-"):
            stem = word[len(prefix) + 1:]
        elif clean.startswith(prefix):
            stem = clean[len(prefix):]
        else:
            continue
        if len(stem) < 4:
            continue
        for idx in (primary, secondary):
            for cand in _spelling_variants(stem):
                if cand in idx:
                    return idx[cand]
    return None


def _lookup_phrase(words, *, prefer_state=False):
    """Resolve a multi-word phrase (with safe plural normalization on its final word)."""
    primary = _STATE_INDEX if prefer_state else _ALL_INDEX
    secondary = _ALL_INDEX if prefer_state else _STATE_INDEX
    head = " ".join(words[:-1])
    for last_var in _spelling_variants(words[-1]):
        phrase = f"{head} {last_var}" if head else last_var
        for idx in (primary, secondary):
            if phrase in idx:
                return idx[phrase]
    return None


def _match_text(text, *, prefer_state=False):
    """Extract ordered, deduplicated glossary entries matched in ``text`` via whole-word / longest n-gram lookup."""
    if not text:
        return []
    raw_tokens = _TOKEN_RE.findall(str(text).lower())
    if not raw_tokens:
        return []

    matches = []
    seen = set()

    def record(hit):
        if hit and hit[1] not in seen:
            seen.add(hit[1])
            matches.append(hit)

    i = 0
    n = len(raw_tokens)
    while i < n:
        matched_span = 0
        max_span = min(_MAX_NGRAM, n - i)
        for span in range(max_span, 1, -1):
            hit = _lookup_phrase(raw_tokens[i:i + span], prefer_state=prefer_state)
            if hit:
                record(hit)
                matched_span = span
                break
        if matched_span:
            i += matched_span
            continue

        tok = raw_tokens[i]
        hit = _lookup_token(tok, prefer_state=prefer_state)
        if hit:
            record(hit)
        elif "-" in tok:
            # Hyphenated modifiers such as "yellowish-brown" or "finely-reticulate": try parts separately
            for sub in tok.split("-"):
                if len(sub) >= 3:
                    record(_lookup_token(sub, prefer_state=prefer_state))
        i += 1
    return matches


def _fact_label(fact):
    """Extract label text from a KnowledgeFact, SimpleNamespace, or dict."""
    if isinstance(fact, dict):
        return fact.get("label") or ""
    return getattr(fact, "label", "") or ""


@functools.lru_cache(maxsize=1)
def all_glossary_terms():
    """Complete, deduplicated, alphabetically sorted catalog of all morphology terms."""
    by_name = {}
    for term, defn, _ in MORPH_STATE_TERMS:
        by_name.setdefault(term.casefold(), {"term": term, "definition": defn, "category": "state"})
    for term, defn in MORPH_BODY_TERMS:
        by_name.setdefault(term.casefold(), {"term": term, "definition": defn, "category": "part"})
    for term, defn, _ in MORPH_PART_TERMS:
        by_name.setdefault(term.casefold(), {"term": term, "definition": defn, "category": "part"})
    for term, defn in MORPH_ATTRIBUTE_TERMS:
        by_name.setdefault(term.casefold(), {"term": term, "definition": defn, "category": "attribute"})
    return tuple(sorted(by_name.values(), key=lambda item: item["term"].casefold()))


@functools.lru_cache(maxsize=1)
def full_glossary_payload():
    """JSON-serializable payload for /taxonomy/morphology-glossary/."""
    terms = list(all_glossary_terms())
    return {
        "count": len(terms),
        "terms": terms,
        "sources": list(MORPH_GLOSSARY_SOURCES),
    }


def build_morph_glossary(traits_list):
    """Build Morphology terms guide context for one taxon's rendered traits list.

    Scans every character-state label (``fact.label``), anatomical body part heading (``part``),
    and subpart/attribute label (``aspect``). Matched character-state words appear first in
    ``shown``, followed by matched anatomical structures/subparts and attributes.
    """
    states = []
    parts = []
    attrs = []
    seen = set()

    def add(hit):
        cat, term, defn = hit
        if term in seen:
            return
        seen.add(term)
        if cat == "state":
            states.append((term, defn))
        elif cat == "part":
            parts.append((term, defn))
        else:
            attrs.append((term, defn))

    for part, characters in traits_list or ():
        part_norm = _norm_key(part)
        part_hits = _match_text(part, prefer_state=False)
        aspect_hits = []
        for aspect, facts in characters or ():
            # 1. Scan every character-state pill label first (including shared & genus-inherited traits)
            for fact in facts or ():
                for hit in _match_text(_fact_label(fact), prefer_state=True):
                    add(hit)
            # 2. Check contextual (part, aspect) pairs like ("pronotum", "anterior slope")
            aspect_norm = _norm_key(aspect)
            ctx_key = _CONTEXT_PART_MAP.get((part_norm, aspect_norm))
            if ctx_key and ctx_key in _ALL_INDEX:
                aspect_hits.append(_ALL_INDEX[ctx_key])
            else:
                # Also match leading subpart before "·" separator (e.g. "anterior slope · sculpture")
                for piece in str(aspect or "").split("·"):
                    piece_norm = _norm_key(piece)
                    sub_ctx = _CONTEXT_PART_MAP.get((part_norm, piece_norm))
                    if sub_ctx and sub_ctx in _ALL_INDEX:
                        aspect_hits.append(_ALL_INDEX[sub_ctx])
                    else:
                        aspect_hits.extend(_match_text(piece, prefer_state=False))
        for hit in part_hits:
            add(hit)
        for hit in aspect_hits:
            add(hit)

    return {
        "shown": states + parts + attrs,
        "body": MORPH_BODY_TERMS,
        "attributes": MORPH_ATTRIBUTE_TERMS,
        "sources": MORPH_GLOSSARY_SOURCES,
        "total_terms": len(all_glossary_terms()),
    }
