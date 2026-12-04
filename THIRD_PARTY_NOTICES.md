# Third-party notices

Vendored writing and humanizer resources retain their original license files beside the materials under src/application_autopilot/resources/. Preserve those notices in redistributed versions.

`data/places.json` is derived from the GeoNames geographical database and is licensed under Creative Commons Attribution 4.0 (CC BY 4.0). Attribution: GeoNames, https://www.geonames.org/. Regenerate the offline index with `python tools/build_gazetteer.py`; the builder downloads the GeoNames source files and keeps only cities15000, first-level administrative regions, countries, and alternate names in English, German, French, Spanish, and Italian.

Review the complete dependency and resource inventory and confirm license compatibility before the first public release.
