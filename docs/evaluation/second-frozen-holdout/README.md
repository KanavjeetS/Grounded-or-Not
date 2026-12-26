# Independently authored, frozen second technical-policy evaluation

The [evaluator report](REPORT.md) and [replay protocol](REPLAY.md) are preserved verbatim.
The four public-policy sources from which the evaluator independently wrote cases were:

- [NASA Open APIs authentication and rate limits](https://api.nasa.gov/assets/html/authentication.html)
- [NOAA Climate Data Online API v2](https://www.ncei.noaa.gov/cdo-web/webservices/v2)
- [USGS FDSN event web service](https://earthquake.usgs.gov/fdsnws/event/1/)
- [National Weather Service API documentation](https://www.weather.gov/documentation/services-web-api)

Hashes of the sealed evidence:

| Artifact | SHA-256 |
|---|---|
| Frozen packet | `020eb6a710220f11e6ce6203d264c4458e901a0e1af6e4924a6a821ebbcbae00` |
| Aggregate REPORT.md | `039eb235ed99f8405f68a9f41bdc8d964fbd81000d6b4b7f161b1f3c8019a7c7` |
| Replay protocol | `00e37f6e1100bba3cbd362f149b3f68409a8230f1596696ca26a5249bad57b0c` |
| Aggregate metrics.json | `2d82b6a959d7d67e9fb4edec926388695c50b39a2120261937c5b053e0cb7d9e` |
| Complete evaluator replay archive | `13c1bd96938a3498c8cf9ccbdee8f8e93c62975f7d4b081b218410efa17e3fac` |

The replay archive, raw outputs and individual case materials are retained separately by the
evaluator and are **not published in this repository**. References to those files in the immutable
report refer to that archive. No threshold or scorer was changed based on this second study.
The optional model emitted fewer false risk labels but also detected fewer real risks, and two
model rows were unavailable. Neither screen improved autonomous delivery: all rows handed off.
This small correlated English-only evaluator-authored sample is not a production or multilingual
qualification and does not include independent external human adjudicators.
