"use client";

import { useEffect, useState } from "react";

import {
  accountApi,
  readableError,
  type CatalogueOptions,
  type ProfileInput,
} from "@/lib/api";

export const emptyProfile: ProfileInput = {
  diet: "veg",
  allergens: [],
  city: "",
  budget: 500,
  address_line: "",
  latitude: 0,
  longitude: 0,
};

interface Props {
  value: ProfileInput;
  onChange: (value: ProfileInput) => void;
}

const diets = [
  ["veg", "Vegetarian"],
  ["jain", "Jain"],
  ["eggetarian", "Eggetarian"],
  ["nonveg", "Non-vegetarian"],
] as const;

function labelForAllergen(code: string) {
  return code.replaceAll("_", " ");
}

export function ProfileFields({ value, onChange }: Props) {
  const [options, setOptions] = useState<CatalogueOptions | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();

    accountApi.options(controller.signal)
      .then(setOptions)
      .catch((reason) => {
        if (!controller.signal.aborted) {
          setError(readableError(reason));
        }
      });

    return () => controller.abort();
  }, []);

  const allergens = Array.from(
    new Set([...(options?.allergens ?? []), ...value.allergens]),
  ).sort();

  return (
    <div className="profile-fields">
      {error && <p className="form-error" role="alert">{error}</p>}

      <label className="field">
        Delivery city
        <select
          required
          value={value.city}
          onChange={(event) => {
            const city = options?.cities.find(
              (item) => item.name === event.target.value,
            );

            if (city) {
              onChange({
                ...value,
                city: city.name,
                latitude: city.latitude,
                longitude: city.longitude,
              });
            }
          }}
        >
          <option value="">
            {options ? "Choose a city" : "Loading cities..."}
          </option>

          {!options && value.city && (
            <option value={value.city}>{value.city}</option>
          )}

          {options?.cities.map((city) => (
            <option key={city.name} value={city.name}>
              {city.name}
            </option>
          ))}
        </select>
      </label>

      <label className="field">
        Delivery address
        <input
          required
          maxLength={500}
          value={value.address_line}
          onChange={(event) => onChange({
            ...value,
            address_line: event.target.value,
          })}
          placeholder="Demo delivery address"
        />
        <small>
          Simulated delivery uses approximate city-centre coordinates.
          A sample address is sufficient.
        </small>
      </label>

      <fieldset className="field">
        <legend>Dietary preference</legend>
        <div className="choice-grid">
          {diets.map(([diet, label]) => (
            <label
              key={diet}
              className={`choice ${value.diet === diet ? "selected" : ""}`}
            >
              <input
                type="radio"
                name="diet"
                checked={value.diet === diet}
                onChange={() => onChange({ ...value, diet })}
              />
              {label}
            </label>
          ))}
        </div>
      </fieldset>

      <fieldset className="field">
        <legend>Allergens to avoid</legend>
        <div className="choice-grid">
          {allergens.map((allergen) => (
            <label
              key={allergen}
              className={`choice allergen ${
                value.allergens.includes(allergen) ? "selected" : ""
              }`}
            >
              <input
                type="checkbox"
                checked={value.allergens.includes(allergen)}
                onChange={() => onChange({
                  ...value,
                  allergens: value.allergens.includes(allergen)
                    ? value.allergens.filter((item) => item !== allergen)
                    : [...value.allergens, allergen],
                })}
              />
              {labelForAllergen(allergen)}
            </label>
          ))}
        </div>
      </fieldset>

      <label className="field">
        Default order budget (INR)
        <input
          type="number"
          required
          min={1}
          max={21474836}
          step={1}
          value={value.budget || ""}
          onChange={(event) => onChange({
            ...value,
            budget: Number(event.target.value),
          })}
        />
      </label>
    </div>
  );
}
