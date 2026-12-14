# ADR 0001: Link tap water to its source by network and water body

- Status: proposed (recommendation: go)
- Date: 2026-12-14

## Context

The project relies on linking tap water results to the groundwater or rivers upstream. No open
dataset gives this link directly, and the coordinates of drinking water abstraction points are
blurred to the main town of the commune. If the link cannot be trusted, the project falls back to
trends and the agent.

We had to answer two questions on Gironde: does the link cover enough communes, and does it point
to the right water?

## Proposed link

1. `communes_udi` gives the communes served by each distribution network (UDI).
2. ADES gives the stations of these communes that sample raw drinking water (network
   `0000000028`), with their groundwater body.
3. A network is linked to all the raw water stations located in the communes it serves.

## Evidence

Source: `scripts/m1_feasibility.py`, run on 2026-12-14, samples since 2021.

**Coverage**

- 123 of 131 networks have at least one raw water station with a known water body.
- They serve 523 of 534 communes, 99% of the population.
- Looking only inside the commune itself, coverage falls to 174 communes. The network level is
  what makes the link work.
- 98.6% of the drinking water volume abstracted in 2024 comes from groundwater, and all of it
  matches a station with a known water body.

**Is it the right water?** Major ions are barely changed by usual treatment, so they act as a
signature of the aquifer. For each network we compared the median in raw water with the median at
the tap. As a control, we predicted the tap from the raw water of the nearest other network, then
from a random one.

| Tracer | Spearman | Median error | With the neighbour's water | With random water |
|---|---|---|---|---|
| Conductivity | 0.92 | 4% | 18% | 35% |
| Sulfate | 0.90 | 14% | 64% | 90% |
| Chloride | 0.84 | 7% | 24% | 56% |
| Sodium | 0.83 | 8% | 30% | 54% |
| Fluoride | 0.76 | 10% | 55% | 82% |
| Nitrate | 0.45 | 19% | 51% | 58% |

The right network predicts tap water much better than its neighbour for every tracer, so the link
carries more than regional similarity. Nitrate is weaker, as expected for a parameter that can be
treated or diluted.

## Decision

Go for Gironde, with the link at network level.

- Use only stations of the raw drinking water network. Filtering barely changes the tracer
  correlations, but industrial site monitoring does not describe a drinking water source.
- Present the link as "the groundwater tapped in the communes of your network", never as the
  exact origin of a given glass of water.
- Use rivers as environmental context in Gironde, not as a source.

## Limits

- 55 of 131 networks draw from several water bodies. A tap result cannot be assigned to one of
  them without using abstracted volumes.
- Water transferred from outside the communes of a network is not seen.
- 8 networks (11 communes) have no link. The product must say so.
- Matching signatures support the link in general. They do not prove where a given pollutant comes
  from.
- Gironde relies almost only on groundwater. The result does not carry over to departments that
  use surface water: rerun the test before extending to Nouvelle-Aquitaine.

## Consequences

- `mart_source_to_tap` is built per network and parameter, then exposed per commune.
- The warehouse needs a bridge between networks and water bodies.
- The PFAS trend angle is weak in Gironde, since tap water results only start in 2025. The link to
  the source becomes the main differentiator, not one option among three.
