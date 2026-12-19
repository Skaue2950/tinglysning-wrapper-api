# Public property sources

Checked on 18 December 2026. This note is what the geographic search is allowed to rely on. A source is not described as free, or as usable commercially, unless a page cited here says so.

The search does not keep a copy of Matriklen, BBR, DAR or the plan register. One request reads the window from the upstream services, computes estimates, and may keep that response in the process-local cache (`OPPORTUNITY_CACHE_TTL`, default 10 minutes). The cache is not a property database.

## What was called live

From this environment, TCP to `geoserver.plandata.dk` (37.49.142.127) and the preprod neighbour `37.49.142.126` connects, and then no bytes come back. That was checked again on the evening of 18 December 2026: a 47-byte HTTP request on port 80 and a TLS ClientHello on port 443 both received nothing, including with a reduced TCP MSS. `www.plandata.dk` itself answers over TLS. The documented WFS URL is still `https://geoserver.plandata.dk/geoserver/wfs`; there is no second production host on the WFS guide. A shorter connect timeout and one retry do not make that host reply. `GET /api/opportunities/search` returns HTTP 502 with that timeout. It does not replace it with an empty map or with sample plans. The same URLs were fetched from another path earlier the same day and returned the JSON described below.

In-process, and successful: Matrikel WFS `GetCapabilities` with no key returned HTTP 401, and Bifrost `POST /search` with no key returned HTTP 401 `missing bearer credential`.

Datafordeler and Bifrost answered from this environment. Both rejected calls with no credentials.

## Plandata.dk WFS

| | |
| --- | --- |
| Documentation | https://www.plandata.dk/webservices and https://www.plandata.dk/webservices/introduktion-til-webservices/wfs |
| Themes | https://www.plandata.dk/webservices/oversigt-over-wfs-temaer |
| Municipal-frame fields | https://www.plandata.dk/teknisk-information/datamodeller/kommuneplanrammer |
| Local-plan fields | https://www.plandata.dk/teknisk-information/datamodeller/lokalplaner |
| Code lists | https://www.plandata.dk/teknisk-information/kategorier-og-koder/kodelister-til-datamodeller and the WFS column in https://www.plandata.dk/publikationer/introduktion-til-digitale-kommuneplaner-og-kommuneplantillaeg |
| Endpoint | `https://geoserver.plandata.dk/geoserver/wfs` (linked from the WFS guide). The test module is `https://geoserverpreprod.plandata.dk/geoserver/wfs` and is not used. |
| Operation | WFS 1.1.0 `GetFeature`, `outputFormat=json`, `srsName=EPSG:4326` |
| Authentication | None on the documented WFS URL. No key is sent. |
| Licence | The webservices page says municipal planning layers, and layers owned by Plan- og Landdistriktsstyrelsen, are CC BY 4.0. CC BY 4.0 allows commercial use with attribution. Danmarks Miljøportal repeats CC BY 4.0 for the adopted municipal-frame dataset: https://arealdata.miljoeportal.dk/datasets/urn:dmp:ds:kommuneplanramme-vedtaget |
| Rate limit | No numeric limit is published in the WFS guide. The guide says large extracts time out and that a geographic limit should be used. This API refuses a window above 4 km² and caps `maxFeatures`. |
| Geographic filter | Yes. Verified. |
| Identifiers | `planid`, `komnr`. Not BFE. Plandata does not identify a cadastral property. |
| Layers used | `pdk:theme_pdk_kommuneplanramme_alle_vedtaget_v`, `pdk:theme_pdk_lokalplandelomraade_vedtaget`, `pdk:theme_pdk_zonekort_v` |

Verified requests:

- `bbox=12.52,55.88,12.54,55.90,EPSG:4326` on the municipal-frame layer returned `numberMatched` 35. Two of the features were plan 11331133 “Område ved Ulvemosen” (`bebygpct` 40, `bebygpctaf` 3, `anvgen` 21, `fzone` 1, `komnr` 223, `datoikraft` 20250624) and plan 11331124 “Piet Heins Vej” (`bebygpct` 40, `bebygpctaf` 3, `anvgen` 11, `fzone` 1, `komnr` 223). The response timestamp was `2026-12-18T17:16:56.846Z`.
- The same window as `CQL_FILTER=BBOX(geometri,720163,6198325,721300,6200614) AND bebygpct>0` returned `numberMatched` 17, including those two plans. A lon/lat CQL box returned `numberMatched` 0, so attribute filters are sent in EPSG:25832.
- `theme_pdk_zonekort_v` in that window returned plan 12183226, `komnr` 223, `zone` 1, `zonestatus` “Byzone”, `kommunenavn` “Hørsholm”, `datoopdt` `2026-03-18T15:34:09.932Z`. `numberMatched` was 2.
- `theme_pdk_lokalplandelomraade_vedtaget` with `minuds>0 OR udsbefor=true` in the same projected box returned `numberMatched` 5. One feature was plan 9717295, “For den nordlige del af Rungsted”, `udsbefor` true, `minuds` null, `komnr` 223.

`anvgen` 11, 21 and 31 match the current code list (bolig, blandet, erhverv), not the older 1–10 list in the introduction page. Unknown codes are returned without a label. `bebygpctaf` uses the WFS list on the introduction page: 1 området som helhed, 2 den enkelte ejendom, 3 den enkelte grund, 4 det enkelte jordstykke. Zone code 1 matched the live label “Byzone”.

A building percentage is only turned into square metres when `bebygpctaf` is 2, 3 or 4. Code 1 is a rule for the whole plan area. It is reported and not spread across properties. If a local-plan subarea contains the point and its `bebygpct` is null, the municipal-frame percentage is not copied in.

`minuds` is the published minimum new plot size in m². `udsbefor` true is the register’s subdivision-ban flag. `iudstykreg` true means the plan says subdivision is regulated elsewhere, and the minimum is then not on this feature. None of these are a subdivision decision.

## Matriklen and EBR (Datafordeler)

| | |
| --- | --- |
| Service page | https://datafordeler.dk/dataoversigt/matriklen-mat/matriklen2-gaeldende-og-foreloebig-wfs/ |
| Entity WFS | https://datafordeler.dk/dataoversigt/matriklen-mat/matriklen-wfs-entiteter/ |
| Object type | https://grunddatamodel.datafordeler.dk/objekttypekatalog/Matrikel/Jordstykke.html |
| Terms | https://gst.dk/data-og-kort/koeb-af-data-og-kort/koeb-af-matrikeldata-og-kort/vilkaar-for-brug-af-frie-geografiske-data-fra-geodatastyrelsen and https://datafordeler.dk/vejledning/brugervilkaar/ejendomsoplysninger-ebr-og-mat/ |
| Endpoint | `https://wfs.datafordeler.dk/MATRIKLEN2/MatGaeldendeOgForeloebigWFS/1.0.0/WFS` |
| Operation | WFS 2.0.0 `GetFeature`, `typeNames=mat:Jordstykke_Gaeldende`, `outputFormat=gml32`, bbox in EPSG:25832 as in the service-page example. GetCapabilities lists only `gml32` and `application/gml+xml; version=3.2`. `application/json` is HTTP 400. |
| Authentication | API key or OAuth. The service page shows `apikey=` on the URL and, on the older example, `username` and `password`. A user and an IT system are created in Datafordeler Administration. Webbruger/tjenestebruger access is described as being phased out at the end of 2026: https://datafordeler.dk/vejledning/brugeradgang/ |
| Access check | `GET` the Matrikel entity WFS `GetCapabilities` with no key returned HTTP 401 and `WWW-Authenticate: Bearer`, empty body, on 18 December 2026. The same URL with `apikey=invalid-example` returned HTTP 401 and a problem JSON saying the key was not recognised. |
| Licence | Geodatastyrelsen states that CC BY 4.0 applies to Matriklen (MAT) and Ejendomsbeliggenhedsregistret (EBR), and that the user may retrieve, share and adapt the data if Geodatastyrelsen is credited. CC BY 4.0 allows commercial use. Dataforsyningen’s terms (version 3.1, August 2024) list Geodatastyrelsen matrikel data under the same licence: https://dataforsyningen.dk/terms |
| Rate limit | No requests-per-minute figure was found on the service pages. The map view is documented with a maximum bounding box of 10 km². WFS `count` is documented as 1–10000 on the entity WFS guide. This API stays under 4 km² and asks for at most 200 parcels. |
| Geographic filter | Documented on the composed WFS (`BBOX` in EPSG:25832). Not executed, because no API key is available. |
| BFE | The Jordstykke object links to SamletFastEjendom. A user story shows `BFEnummer` on some views: https://confluence.kds.dk/pages/viewpage.action?pageId=30511259 . Live `Jordstykke_Gaeldende` GML includes `samletFastEjendomLokalId`, `id.lokalId`, `matrikelnummer`, `ejerlavskode` and `registreretAreal`, and does not include `BFEnummer`. The published SamletFastEjendom attribute list (https://grunddatamodel.datafordeler.dk/objekttypekatalog/Matrikel/SamletFastEjendom.html) does not name a BFE field that can be joined from that local id. The local id is not copied into `bfe_nummer`. The parser still accepts `BFEnummer`, `bfeNummer` and `samletFastEjendomBFEnummer` when a response actually contains one. |
| Area | `registreretAreal` is the registered area in whole square metres. The object catalogue says it is not necessarily the geometric area. |
| Limitation | The entity WFS for Jordstykke is documented as having no geometry. The composed `Jordstykke_Gaeldende` layer is the one whose example uses a bounding box, because it joins Jordstykke with Lodflade. That join was not seen live. REST for Matriklen2 is documented as closing on 15 January 2027 and is not called. Matriklen.dk forbids automated collection: https://www.matriklen.dk/data-og-vilkaar . It is not called. |

`DATAFORDELER_API_KEY` is the only switch. Unset, the source status is `credentials_required` and no Matrikel request is made.

## BBR (Datafordeler)

| | |
| --- | --- |
| GraphQL page | https://datafordeler.dk/dataoversigt/bygnings-og-boligregistret-bbr/bbr-graphql/ |
| WFS page | https://datafordeler.dk/dataoversigt/bygnings-og-boligregistret-bbr/bbr-wfs-entiteter/ |
| Bygning | https://grunddatamodel.datafordeler.dk/objekttypekatalog/Bygninger%20og%20boliger/Bygning.html |
| Ejendomsrelation | https://grunddatamodel.datafordeler.dk/objekttypekatalog/Bygninger%20og%20boliger/Ejendomsrelation.html |
| WFS guide | https://confluence.kds.dk/spaces/DML/pages/219514136/WFS+p%C3%A5+Datafordeleren |
| Endpoint | `https://wfs.datafordeler.dk/BBR/BBR_WFS/1.0.0/WFS` |
| Operation | WFS 2.0.0 `GetFeature`, `typeName=bygning_current`, `outputFormat=application/json`, bbox in EPSG:25832 with no CRS suffix and no `srsName`. The guide’s example is `tekniskanlaeg_current` with `bbox=minx,miny,maxx,maxy`. `srsName=EPSG:4326` is not sent, because the bbox is in metres and the service default CRS is EPSG:25832. |
| Authentication | API key or OAuth, same administration as Matriklen. The GraphQL page says security zone 0. `POST https://graphql.datafordeler.dk/BBR/v3` with no key returned HTTP 401. |
| Licence | The GraphQL page says data must not be used so that it looks as if the authority approves or endorses the user, and that the recipient must follow personal-data rules because the records can identify a property. It does not say CC BY. Commercial use is therefore not claimed from that page. |
| Fee | The service page does not state a recurring licence fee. Access still requires a Datafordeler user and a key. This note does not call the register free beyond that. |
| Rate limit | No numeric limit was found on the BBR service page. A third-party catalogue recorded that absence on 11 November 2026: https://apis.io/rate-limits/datafordeler-dk/datafordeler-dk-rate-limits/ . This API asks for at most 200 buildings. If `numberMatched` is higher, floor area is left null rather than summed from a partial set. |
| Geographic filter | Documented for entity WFS layers that have a geometry. Not executed without a key. |
| BFE | `bfeNummer` is on Ejendomsrelation, not on Bygning. Buildings are matched to a parcel by the building point (`geometry` or `byg404Koordinat`). The coordinate field is mandatory in the object model. The live WFS shape was not seen. |
| Floor area | `byg038SamletBygningsareal` is the sum of storey areas excluding basement and roof floor. The WFS guide says `_current` also returns historical and shelved objects, and that `status` is the lifecycle filter. D0180 lists 6 as Opført and 7 as Gældende. Those two, and the labels Opført and Gældende, are summed. Another known lifecycle leaves the floor area null. An unrecognised status also leaves it null. It is not treated as zero. A missing area does the same. A building point outside the search window is not requested, so a parcel that crosses the window edge also leaves floor area null. |
| Not called | BBR GraphQL. The WFS bbox is the geographic operation. |

## DAR and Dataforsyningen Bifrost

| | |
| --- | --- |
| Bifrost | https://docs.dataforsyningen.dk/bifrost (updated 17 December 2026) |
| Search | https://docs.dataforsyningen.dk/bifrost/search |
| Terms | https://dataforsyningen.dk/terms |
| Keys | https://dataforsyningen.dk/help |
| Base URL | `https://bifrost.dataforsyningen.dk` |
| Authentication | Bearer API key, or `token` query parameter, on `/resolve`, `/search`, `/project` and `/compose`. `/health` is documented as open; from this environment it returned HTTP 403 `RBAC: access denied`. |
| Access check | `POST /search` with no key returned HTTP 401 `{"detail":"missing bearer credential"}`. |
| What it can do | `target` `ejendom` and `jordstykke` return geometry. An `ejendom` match carries `components.bfenummer`. |
| Licence | The terms say free geographic data are made available to public bodies, companies, associations and private use, and that the owner’s own terms apply per dataset. Matrikel and GeoDanmark are listed under CC BY 4.0. A key is still required. |
| Key lifetime | From 30 November 2026, a key on a user account lasts 14 days. A key on an organisation can last up to 2 years. |
| Rate limit | Not copied here; the errors page was not fully retrieved. |
| Used | No. Address search is not required for the window search, and no key is available. |

DAWA is not a current source. `dawa.aws.dk` had no DNS on 18 December 2026, and DAWA closed on 1 October 2026. `GET https://api.dataforsyningen.dk/jordstykker` returned HTTP 401 `Unauthorized`. Grundfast and similar DAWA replacements are commercial services. They are not wired in.

Deal-radar resolves a named area with official successors: Dataforsyningen's DAWA-compatible postcode API when a token is accepted, Datafordeler DAGI GraphQL when `DATAFORDELER_API_KEY` is set, and Klimadatastyrelsen's Adressevælger (`https://adressevaelger.dk`, token currently recommended as `adressevaelger123`). If those do not return a polygon, a Boligsiden address-coordinate sample may bound the window, and the response names that source. A guessed city box is not used.

## Ejerfortegnelsen (EJF)

| | |
| --- | --- |
| Access | https://confluence.kds.dk/spaces/DML/pages/299630597/Dataadgang+til+Ejerfortegnelsen (updated 16 December 2026) |
| Schema | https://datafordeler.dk/dataoversigt/ejerfortegnelsen-ejf/ejerfortegnelsen-graphql-skema/ |
| Authentication | MitID Erhverv, an IT system, an IP allow list, a completed access form, and OAuth. The schema page says an API key does not work. |
| Data | Confidential. Owner data is personal data. Public-authority-only entities exist. |
| Used | No. The opportunity search does not request owners. The public tinglysning book remains a separate address lookup. |

## GeoDanmark

Listed under CC BY 4.0 on https://dataforsyningen.dk/terms . Current API access goes through Dataforsyningen and needs a key. A building footprint is not `byg038SamletBygningsareal` and is not used as floor area.

## Commercial providers

`COMMERCIAL_PROVIDER_URL` and `COMMERCIAL_PROVIDER_API_KEY` are optional. Both must be set before any call. The request is `GET {url}/parcels?west&south&east&north&limit` with `Authorization: Bearer`. The body must be `{"parcels": [ ... ]}`. A parcel may include `bfe_nummer`, `matrikelnummer`, `ejerlav_code`, `ejerlav_name`, `plot_area_m2`, `centroid` and GeoJSON `geometry`. Missing fields stay missing. A Matrikel area is not replaced when both exist; the commercial area is returned separately as `commercial_plot_area_m2`.

No vendor is configured by default. Grundfast, Databroen and Boligsiden were not added. Boligsiden sales are a separate open pull request and are not part of this search.

## CVR

Used only by `GET /api/dossier`, and only when the tingbog owner name is a company.

| | |
| --- | --- |
| Endpoint | `https://cvrapi.dk/api` |
| Documentation | https://cvrapi.dk/documentation |
| Terms | https://cvrapi.dk/terms (in force since 24 May 2019) |
| Access | No account and no API key. A descriptive User-Agent is required. |
| Limit | 50 lookups per IP per day. `QUOTA_EXCEEDED` stops the lookup. The dossier does not invent a company. |
| What is read | One exact name match: CVR number, name, address, industry, `protected`, `enddate`, `creditbankrupt`, and the `owners` list returned in that response. |
| What is not read | Private persons. Phone, e-mail and production units are not copied into the response. Participants are not looked up again. Datafordeler CVR and the Erhvervsstyrelsen system-to-system API need an account and are not called. CVRPerson is not requested. Ejerfortegnelsen is not queried. Social-media profiles are not collected. |

`owners` on that API is a list of names, or null. A name that itself looks like a company is shown under `other_companies` as a CVR relation, not as another property. Production units are P-numbers of the same company and are not listed there.

## How an estimate is made

Building rights, only when all of these are present:

- registered parcel area
- a published `bebygpct` whose basis is per property, per plot or per parcel
- a summed BBR `byg038` for buildings with status `Gældende` inside a parcel that sits wholly in the window

`theoretical = area × percentage / 100`. `residual = theoretical − existing`. `potential` is true only when `residual > 0`. Confidence is `low`. The text on the estimate says it is not a determination.

Subdivision, only when all of these are present:

- zone label `Byzone`
- `udsbefor` is not true
- the parcel is not a fælleslod and the matrikelnummer does not start with `7000`
- `minuds` and registered area are both present

`potential` is true only when the registered area is at least twice `minuds`. Confidence is `low`. Landzone, summer-house zone, a missing zone, a missing minimum and a road parcel leave `potential` null.

When several plan polygons contain the point, the smallest is the one whose attributes are used, and the other ids are listed. That is a geometric choice, not a legal precedence rule, and the estimate says so by naming the feature it used.
