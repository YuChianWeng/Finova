/** Only the private, isolated-owner PWA build enables the phase A flow. */
export const IOS_PWA = import.meta.env.MODE === "ios-pwa";
